#!/usr/bin/env python3
"""
SharePoint to Local File Sync Script
Syncs PDF, CSV, DOCX files from SharePoint to a local directory.
Uses Azure App Registration for authentication.
"""

import os
import sys
import json
import shutil
import logging
from datetime import datetime
from pathlib import Path
from typing import Optional
from enum import Enum

from azure.identity import AzureClientCredentialAuthenticationPolicy, Credential
from azure.core.credentials import TokenCredential
from azure.identity import ClientSecretCredential
from azure.graphrbac.generated import *  # type: ignore
from azure.storage.blob.aio import BlobServiceClient

# =============================================================================
# CONFIGURATION
# =============================================================================
# Load from environment or use defaults
class Config:
    def __init__(self):
        # Authentication
        self.client_id = os.getenv("CLIENT_ID")
        self.client_secret = os.getenv("CLIENT_SECRET")
        self.tenant_id = os.getenv("TENANT_ID")

        # SharePoint
        self.sharepoint_site_url = os.getenv("SHAREPOINT_SITE_URL")  
        self.sharepoint_folder_path = os.getenv("SHAREPOINT_FOLDER_PATH", "/site/path/folder/subfolder")

        # Local storage
        self.local_output_dir = os.getenv("LOCAL_OUTPUT_DIR", "./synced_files")

        # Filter file extensions (lowercase)
        self.allowed_extensions = {
            ".pdf", ".csv", ".docx", ".doc", ".xlsx", ".xls"
        }

        # Sync settings
        self.sync_mode = os.getenv("SYNC_MODE", "new_and_modified")  # "new_only",
"new_and_modified", "all"

        # Logging
        self.log_dir = os.getenv("LOG_DIR", "./logs")

        # Rate limiting (Graph API requests)
        self.request_delay = float(os.getenv("REQUEST_DELAY", "1.0"))

# =============================================================================
# ERROR HANDLING
# =============================================================================
class SharepointError(Exception):
    """Custom exception for SharePoint operations"""
    pass

class FileDownloadError(Exception):
    """Custom exception for file download failures"""
    pass

class DirtyFilenameError(Exception):
    """Custom exception for invalid filenames"""
    def __init__(self, filename, error_message):
        super().__init__(f"Invalid filename '{filename}': {error_message}")
        self.filename = filename
        self.error_message = error_message

# =============================================================================
# SANITIZATION UTILITIES
# =============================================================================
class Sanitizer:
    """Handles dirty filenames and path sanitization"""

    @staticmethod
    def sanitize_filename(filename: str) -> tuple[str, Optional[str]]:
        """
        Sanitize a filename by removing/renaming invalid characters.
        Returns (sanitized_filename, original_error_message).

        SharePoint invalid characters: < > : " / \\ | ? *
        Windows invalid characters: \ / : * ? " < >
        """
        # Create sanitized filename
        sanitized = filename

        # Remove invalid characters
        invalid_chars = '<>:"/\\|?*'
        for char in invalid_chars:
            sanitized = sanitized.replace(char, "_")

        # Remove path components
        sanitized = os.path.basename(sanitized)

        # Limit length (SharePoint limit is 400 chars for names)
        if len(sanitized) > 255:
            sanitized = sanitized[:255]

        # Ensure no leading/trailing spaces or dots
        sanitized = sanitized.strip()

        # Handle empty filename
        if not sanitized or sanitized == "..." or sanitized == "..":
            sanitized = f"{datetime.now().strftime('%Y%m%d_%H%M%S')}_{filename[:50]}"

        return sanitized, None

    @staticmethod
    def validate_path(path: str) -> tuple[bool, Optional[str]]:
        """Validate and sanitize a file path"""
        if not path:
            return False, "Path cannot be empty"

        # Check for null bytes
        if '\x00' in path:
            return False, "Path contains null bytes"

        # Check for excessively long paths (Windows limit: 260 chars by default)
        # We can increase this with long paths enabled, but 400 chars should be safe
        if len(path) > 400:
            return False, f"Path too long (max 400 chars): {len(path)} chars"

        # Check for reserved Windows names
        reserved_names = {
            'CON', 'PRN', 'AUX', 'NUL',
            'COM1', 'COM2', 'COM3', 'COM4', 'COM5', 'COM6', 'COM7', 'COM8', 'COM9',
            'LPT1', 'LPT2', 'LPT3', 'LPT4', 'LPT5', 'LPT6', 'LPT7', 'LPT8', 'LPT9'
        }

        path_lower = os.path.basename(path).upper()
        for name in reserved_names:
            if path_lower == name:
                return False, f"Path contains reserved Windows name: {name}"

        return True, None

# =============================================================================
# SHARPOINT CLIENT
# =============================================================================
class SharePointClient:
    """Handles SharePoint operations using Azure credentials"""

    def __init__(self, config: Config):
        self.config = config
        self.credential = None
        self.client = None

    def authenticate(self) -> None:
        """Authenticate using ClientSecretCredential"""
        try:
            # Create credential
            self.credential = ClientSecretCredential(
                tenant_id=self.config.tenant_id,
                client_id=self.config.client_id,
                client_secret=self.config.client_secret
            )

            # Verify authentication
            token = self.credential.get_token("https://graph.microsoft.com/.default")

            # Create SharePoint client
            self.client = SharePointFileClient(
                site_url=self.config.sharepoint_site_url,
                path=self.config.sharepoint_folder_path,
                credential=self.credential
            )

            logging.info(f"✅ Authentication successful for tenant:
{self.config.tenant_id[:8]}...")

        except Exception as e:
            logging.error(f"❌ Authentication failed: {e}")
            raise SharepointError(f"Failed to authenticate: {e}")

    def check_connection(self) -> bool:
        """Check if we can reach SharePoint"""
        try:
            # List files to verify connection
            self.client.list_files()
            return True
        except Exception as e:
            logging.error(f"❌ Connection check failed: {e}")
            return False

    def list_files(self) -> list:
        """List all files in the specified SharePoint folder"""
        try:
            files = self.client.list_files()
            logging.info(f"📂 Found {len(files)} files in
'{self.config.sharepoint_folder_path}'")
            return files
        except Exception as e:
            logging.error(f"❌ Failed to list files: {e}")
            return []

    def get_file_metadata(self, file_id: str) -> Optional[dict]:
        """Get metadata for a specific file"""
        try:
            metadata = self.client.get_file_metadata(file_id)
            return metadata
        except Exception as e:
            logging.error(f"❌ Failed to get metadata for {file_id}: {e}")
            return None

    def download_file(self, file_id: str, local_path: str) -> tuple[bool, str]:
        """
        Download a file from SharePoint to local directory.
        Returns (success, message).
        """
        try:
            # Ensure local directory exists
            Path(local_path).parent.mkdir(parents=True, exist_ok=True)

            # Download file
            with self.client.download_file(file_id) as file:
                with open(local_path, 'wb') as local_file:
                    local_file.write(file.read())

            logging.info(f"✅ Downloaded: {local_path} ({file.size} bytes)")
            return True, "File downloaded successfully"

        except Exception as e:
            # Handle specific errors
            if "FileNotFound" in str(e) or "404" in str(e):
                logging.error(f"⚠️ File not found on SharePoint: {local_path}")
                return False, "File not found on SharePoint"
            elif "AccessDenied" in str(e):
                logging.error(f"⚠️ Access denied to file: {local_path}")
                return False, "Access denied to file"
            else:
                logging.error(f"❌ Failed to download {local_path}: {e}")
                return False, str(e)

    def delete_local_file(self, local_path: str) -> bool:
        """Delete a local file (for backup removal or cleanup)"""
        try:
            if Path(local_path).exists():
                Path(local_path).unlink()
                logging.info(f"🗑️ Deleted local file: {local_path}")
                return True
            return False
        except Exception as e:
            logging.error(f"❌ Failed to delete {local_path}: {e}")
            return False

# =============================================================================
# SHARPOINT FILE CLIENT (simplified using Python SDKs)
# =============================================================================
class SharePointFileClient:
    """
    Simplified SharePoint client using MSAL and Graph API.
    Note: For production, consider using the official SharePoint Python SDK.
    """

    def __init__(self, site_url: str, path: str, credential: TokenCredential):
        self.site_url = site_url.rstrip('/')
        self.path = path
        self.credential = credential
        self.graph_client = GraphClient(credential)

    def list_files(self) -> list:
        """List files in the specified folder"""
        try:
            # Use Graph API to list files
            files = self.graph_client.list_drive_items(self.path)
            return files
        except Exception as e:
            logging.error(f"Failed to list files: {e}")
            return []

    def get_file_metadata(self, file_id: str) -> dict:
        """Get metadata for a file"""
        try:
            metadata = self.graph_client.get_drive_item(file_id)
            return metadata
        except Exception as e:
            logging.error(f"Failed to get metadata: {e}")
            return None

    def download_file(self, file_id: str):
        """Download a file"""
        try:
            file_client = self.graph_client.download_drive_item(file_id)
            return file_client
        except Exception as e:
            logging.error(f"Failed to download file: {e}")
            return None

# =============================================================================
# GRAPH CLIENT
# =============================================================================
class GraphClient:
    """Microsoft Graph API client"""

    GRAPH_API_VERSION = "v1.0"

    def __init__(self, credential: TokenCredential):
        self.credential = credential
        self._session = None

    def _get_session(self):
        """Get a new session if needed"""
        if self._session is None:
            self._session = requests.Session()
            self._session.auth = (self.credential, None)  # Simplified auth
        return self._session

    def get_drive_item(self, item_id: str) -> dict:
        """Get a DriveItem by ID"""
        # Construct Graph API URL
        # Example: https://graph.microsoft.com/v1.0/me/drive/items/{item_id}
        url =
f"https://graph.microsoft.com/{self.GRAPH_API_VERSION}/drive/items/{item_id}"

        session = self._get_session()
        response = session.get(url)
        response.raise_for_status()

        return response.json()

    def list_drive_items(self, path: str) -> list:
        """List items in a folder path"""
        # Note: This is simplified - real implementation requires proper folder ID
resolution
        # For production, you need to get the folder ID first

        # Use the Graph API to list items
        # Example: https://graph.microsoft.com/v1.0/me/drive/root:/{path}:children
        if ':' in path:
            parent_path, folder_path = path.rsplit(':', 1)
        else:
            parent_path = ''
            folder_path = path

        # Construct URL
        if parent_path:
            url = f"https://graph.microsoft.com/{self.GRAPH_API_VERSION}/drives/{pare
nt_path}/root:/{folder_path}:children"
        else:
            # Root drive
            url =
f"https://graph.microsoft.com/{self.GRAPH_API_VERSION}/drives/b!root/children"

        session = self._get_session()
        response = session.get(url)
        response.raise_for_status()

        items = response.json().get("value", [])
        return items

    def download_drive_item(self, item_id: str):
        """Download a DriveItem"""
        # Get the item first to get the download URL
        item = self.get_drive_item(item_id)

        # Get the download URL from the item
        # The item might have a "@microsoft.graph.downloadUrl" property
        if "@microsoft.graph.downloadUrl" in item:
            download_url = item["@microsoft.graph.downloadUrl"]

            # Use MSGraph to download the file
            session = self._get_session()
            response = session.get(download_url, stream=True)
            response.raise_for_status()

            # Return a file-like object
            class FileStream:
                def __init__(self, response):
                    self.response = response
                def read(self, size=-1):
                    if size == -1:
                        return self.response.content
                    return self.response.raw.read(size)
                def __enter__(self):
                    return self
                def __exit__(self, *args):
                    pass
            return FileStream(response)

        # Alternative: use the HTTP client
        # For simplicity, we'll return the stream directly
        session = self._get_session()
        response = session.get(f"https://graph.microsoft.com/{self.GRAPH_API_VERSION}
/drive/items/{item_id}/content", stream=True)
        response.raise_for_status()

        class FileStream:
            def __init__(self, response):
                self.response = response
            def read(self, size=-1):
                if size == -1:
                    return self.response.content
                return self.response.raw.read(size)
            def __enter__(self):
                return self
            def __exit__(self, *args):
                pass
        return FileStream(response)

# =============================================================================
# MAIN SYNC LOGIC
# =============================================================================
def sync_sharepoint_files(config: Config):
    """
    Main function to sync SharePoint files to local directory.
    """
    # Initialize logging
    log_dir = Path(config.log_dir)
    log_dir.mkdir(parents=True, exist_ok=True)

    logging.basicConfig(
        level=logging.INFO,
        format='%(asctime)s - %(name)s - %(levelname)s - %(message)s',
        handlers=[
            logging.FileHandler(log_dir / 'sync.log'),
            logging.StreamHandler()
        ]
    )

    logger = logging.getLogger(__name__)

    # Create clients
    try:
        client = SharePointClient(config)
        client.authenticate()
        client.check_connection()

        logger.info("✅ Connected to SharePoint successfully")

    except SharepointError as e:
        logger.error(f"❌ Failed to connect to SharePoint: {e}")
        sys.exit(1)
    except Exception as e:
        logger.error(f"❌ Unexpected error: {e}")
        sys.exit(1)

    # List files
    try:
        remote_files = client.list_files()
    except Exception as e:
        logger.error(f"❌ Failed to list files: {e}")
        sys.exit(1)

    if not remote_files:
        logger.info("ℹ️ No files found in the specified folder.")
        return

    # Initialize sync
    sync = SyncManager(client, config)

    # Sync files
    try:
        sync.sync_files()
    except Exception as e:
        logger.error(f"❌ Sync failed: {e}")
        sys.exit(1)

    logger.info("✅ Sync completed successfully")

class SyncManager:
    """Manages the sync operation"""

    def __init__(self, client: SharePointClient, config: Config):
        self.client = client
        self.config = config

    def sync_files(self) -> None:
        """
        Sync files based on the configured sync mode.
        Modes:
        - "new_only": Only download new files (by file_id not in local cache)
        - "new_and_modified": Download files modified in the last 24h
        - "all": Download all files
        """
        local_files = self._get_local_files()
        remote_files = self.client.list_files()

        # Determine which files to sync
        files_to_sync = self._determine_files_to_sync(remote_files, local_files)

        # Sync each file
        for remote_file in files_to_sync:
            self._sync_file(remote_file, local_files)

    def _get_local_files(self) -> dict:
        """Get a dictionary of local files with their metadata"""
        local_files = {}
        sync_dir = self.config.local_dir
        sync_dir.mkdir(parents=True,