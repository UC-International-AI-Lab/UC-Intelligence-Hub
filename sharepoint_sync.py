import os
import json
from pathlib import Path
from office365.sharepoint.client_context import ClientContext
from office365.runtime.auth.client_credential import ClientCredential
from dotenv import load_dotenv

# Load environment variables from .env file
load_dotenv()

# ==========================================
# CONFIGURATION VARIABLES
# ==========================================
# 1. Your Azure App Credentials (Secrets loaded from .env)
CLIENT_ID = os.getenv("AZURE_CLIENT_ID")
CLIENT_SECRET = os.getenv("AZURE_CLIENT_SECRET")

# 2. SharePoint URLs
SHAREPOINT_SITE_URL = os.getenv("SHAREPOINT_SITE_URL", "https://ucincinnati.sharepoint.com/sites/YourPartnershipSite")
SHAREPOINT_FOLDER_PATH = os.getenv("SHAREPOINT_FOLDER_PATH", "Shared Documents/Agreements") 

# 3. Local Storage
# Saving to a 'tmp' folder relative to the script
BASE_DIR = os.path.dirname(os.path.abspath(__file__))
LOCAL_DOWNLOAD_DIR = os.path.join(BASE_DIR, "tmp", "rag_staging_data")
MANIFEST_FILE = os.path.join(BASE_DIR, "tmp", "sync_manifest.json")

if not CLIENT_ID or not CLIENT_SECRET:
    raise ValueError("Missing Azure App Credentials. Please set them in your .env file.")
# ==========================================

def load_manifest():
    """Loads the local JSON manifest to track file versions."""
    if os.path.exists(MANIFEST_FILE):
        with open(MANIFEST_FILE, 'r') as f:
            return json.load(f)
    return {}

def save_manifest(manifest):
    """Saves the tracking data back to JSON."""
    with open(MANIFEST_FILE, 'w') as f:
        json.dump(manifest, f, indent=4)

def connect_to_sharepoint():
    """Authenticates using Azure App Registration (Headless/Daemon flow)."""
    print("Connecting to SharePoint...")
    ctx = ClientContext(SHAREPOINT_SITE_URL).with_credentials(
        ClientCredential(CLIENT_ID, CLIENT_SECRET)
    )
    return ctx

def sync_folder(ctx, folder_url, local_dir):
    """Downloads files and subfolders from SharePoint recursively."""
    manifest = load_manifest()
    download_count = [0]  # List used to modify inside nested function
    
    def process_folder(current_folder_url, current_local_dir):
        Path(current_local_dir).mkdir(parents=True, exist_ok=True)
        folder = ctx.web.get_folder_by_server_relative_url(current_folder_url)
        
        ctx.load(folder.files)
        ctx.load(folder.folders)
        ctx.execute_query()

        print(f"Scanning folder: '{current_folder_url}'...")

        for file in folder.files:
            # Use the server relative URL as a unique key for the manifest
            manifest_key = file.serverRelativeUrl
            last_modified = str(file.time_last_modified) 
            
            if manifest_key not in manifest or manifest[manifest_key] != last_modified:
                local_path = os.path.join(current_local_dir, file.name)
                
                print(f"Downloading/Updating: {manifest_key}")
                with open(local_path, "wb") as local_file:
                    file.download(local_file)
                    ctx.execute_query()
                
                manifest[manifest_key] = last_modified
                download_count[0] += 1
            else:
                print(f"Skipping (Already up-to-date): {manifest_key}")

        # Recursively process subfolders
        for sub_folder in folder.folders:
            process_folder(sub_folder.serverRelativeUrl, os.path.join(current_local_dir, sub_folder.name))

    process_folder(folder_url, local_dir)

    save_manifest(manifest)
    print(f"Sync complete. Downloaded {download_count[0]} files.")

if __name__ == "__main__":
    try:
        sp_context = connect_to_sharepoint()
        sync_folder(sp_context, SHAREPOINT_FOLDER_PATH, LOCAL_DOWNLOAD_DIR)
    except Exception as e:
        print(f"An error occurred: {e}")