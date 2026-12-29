import os
import io
import json
import sys
from google.auth.transport.requests import Request
from google.oauth2.credentials import Credentials
from googleapiclient.discovery import build
from googleapiclient.http import MediaIoBaseDownload, MediaFileUpload
from googleapiclient.errors import HttpError

# कॉन्फ़िगरेशन
SCOPES = [
    'https://www.googleapis.com/auth/drive.readonly',
    'https://www.googleapis.com/auth/youtube.upload'
]
DAILY_UPLOAD_LIMIT = 6  # YouTube API की डेली लिमिट के हिसाब से
PROGRESS_FILE = 'progress.json'
TEMP_VIDEO_FILE = 'temp_video.mp4'

# GitHub Secrets से क्रेडेंशियल लोड करना
CLIENT_SECRETS_FILE = '1.json'
TOKEN_FILE = 'token.json'

def setup_credentials_from_env():
    """GitHub Actions के एनवायरनमेंट वेरिएबल से JSON फ़ाइलें बनाता है"""
    client_secrets_env = os.environ.get('CLIENT_SECRETS_JSON')
    token_env = os.environ.get('TOKEN_JSON')

    if client_secrets_env and not os.path.exists(CLIENT_SECRETS_FILE):
        with open(CLIENT_SECRETS_FILE, 'w', encoding='utf-8') as f:
            f.write(client_secrets_env)

    if token_env and not os.path.exists(TOKEN_FILE):
        with open(TOKEN_FILE, 'w', encoding='utf-8') as f:
            f.write(token_env)

def get_services():
    """Google Drive और YouTube API सर्विस ऑब्जेक्ट बनाता है"""
    setup_credentials_from_env()
    creds = None

    if os.path.exists(TOKEN_FILE):
        creds = Credentials.from_authorized_user_file(TOKEN_FILE, SCOPES)

    if not creds or not creds.valid:
        if creds and creds.expired and creds.refresh_token:
            creds.refresh(Request())
            with open(TOKEN_FILE, 'w', encoding='utf-8') as token:
                token.write(creds.to_json())
        else:
            print("Error: token.json नहीं मिला या इनवैलिड है।")
            print("कृपया लोकल मशीन पर ऑथेंटिकेशन पूरा करके TOKEN_JSON को GitHub Secrets में जोड़ें।")
            sys.exit(1)

    drive_service = build('drive', 'v3', credentials=creds)
    youtube_service = build('youtube', 'v3', credentials=creds)
    return drive_service, youtube_service

def load_progress():
    """अपलोड किए गए वीडियो और अगले नंबर का डेटा लोड करता है"""
    if os.path.exists(PROGRESS_FILE):
        with open(PROGRESS_FILE, 'r', encoding='utf-8') as f:
            return json.load(f)
    return {"uploaded_ids": [], "next_number": 1}

def save_progress(progress):
    """प्रोग्रेस को सेव करता है"""
    with open(PROGRESS_FILE, 'w', encoding='utf-8') as f:
        json.dump(progress, f, indent=2)

def list_drive_videos(drive_service, folder_id):
    """दिए गए Google Drive फ़ोल्डर से सभी वीडियो फ़ाइलें लाता है"""
    query = f"'{folder_id}' in parents and mimeType contains 'video/' and trashed = false"
    videos = []
    page_token = None

    while True:
        response = drive_service.files().list(
            q=query,
            spaces='drive',
            fields='nextPageToken, files(id, name, mimeType)',
            orderBy='name',
            pageToken=page_token
        ).execute()
        videos.extend(response.get('files', []))
        page_token = response.get('nextPageToken', None)
        if page_token is None:
            break

    return videos

def download_video(drive_service, file_id, destination):
    """Google Drive से वीडियो डाउनलोड करता है"""
    request = drive_service.files().get_media(fileId=file_id)
    with io.FileIO(destination, 'wb') as fh:
        downloader = MediaIoBaseDownload(fh, request, chunksize=10 * 1024 * 1024)
        done = False
        while not done:
            status, done = downloader.next_chunk()
            if status:
                print(f"डाउनलोड हो रहा है: {int(status.progress() * 100)}%")

def upload_to_youtube(youtube_service, file_path, title, description):
    """YouTube पर वीडियो को Private अपलोड करता है"""
    body = {
        'snippet': {
            'title': str(title),
            'description': description,
            'categoryId': '27'  # 27 = Education
        },
        'status': {
            'privacyStatus': 'private',
            'selfDeclaredMadeForKids': False
        }
    }

    media = MediaFileUpload(file_path, chunksize=10 * 1024 * 1024, resumable=True)
    request = youtube_service.videos().insert(
        part=','.join(body.keys()),
        body=body,
        media_body=media
    )

    response = None
    while response is None:
        status, response = request.next_chunk()
        if status:
            print(f"YouTube पर अपलोड हो रहा है: {int(status.progress() * 100)}%")

    print(f"अपलोड पूरा! वीडियो ID: {response.get('id')} | टाइटल: {title}")
    return response.get('id')

def main():
    # GitHub Secrets से या सीधे यहाँ अपना Google Drive Folder ID डालें
    folder_id = os.environ.get('DRIVE_FOLDER_ID', 'YOUR_DRIVE_FOLDER_ID_HERE')

    if folder_id == 'YOUR_DRIVE_FOLDER_ID_HERE' or not folder_id:
        print("Error: DRIVE_FOLDER_ID सेट नहीं है।")
        sys.exit(1)

    drive_service, youtube_service = get_services()
    progress = load_progress()
    uploaded_ids = set(progress.get("uploaded_ids", []))
    next_number = progress.get("next_number", 1)

    print("Google Drive से वीडियो की लिस्ट निकाली जा रही है...")
    videos = list_drive_videos(drive_service, folder_id)
    print(f"कुल {len(videos)} वीडियो मिले।")

    uploaded_today = 0

    for video in videos:
        if uploaded_today >= DAILY_UPLOAD_LIMIT:
            print(f"आज की सीमा ({DAILY_UPLOAD_LIMIT} वीडियो) पूरी हो गई। कल फिर चलेगा।")
            break

        file_id = video['id']
        original_name = video['name']

        if file_id in uploaded_ids:
            continue

        print(f"\nप्रोसेसिंग शुरू: {original_name} (टाइटल होगा: {next_number})")
        try:
            download_video(drive_service, file_id, TEMP_VIDEO_FILE)
            upload_to_youtube(
                youtube_service,
                TEMP_VIDEO_FILE,
                title=str(next_number),
                description=f"Original File: {original_name}"
            )

            uploaded_ids.add(file_id)
            progress["uploaded_ids"] = list(uploaded_ids)
            next_number += 1
            progress["next_number"] = next_number
            save_progress(progress)
            uploaded_today += 1

        except HttpError as e:
            print(f"API Error ({original_name}): {e}")
            if e.resp.status == 403 and 'quota' in str(e).lower():
                print("YouTube API का डेली कोटा खत्म हो गया।")
                break
        except Exception as e:
            print(f"Error ({original_name}): {e}")
        finally:
            if os.path.exists(TEMP_VIDEO_FILE):
                os.remove(TEMP_VIDEO_FILE)

    print(f"\nआज कुल {uploaded_today} वीडियो अपलोड हुए।")

if __name__ == '__main__':
    main()
    
