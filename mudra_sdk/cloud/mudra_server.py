"""
Mudra Server
Main API client for interacting with Mudra cloud services
"""

import base64
import io
import json
import os
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from typing import Optional, Dict, Any, Callable, List
from threading import Lock
import requests
from requests.exceptions import HTTPError, RequestException

from .api_config import Endpoint, HttpMethod, ResponseCode
from .auth_storage import AuthStorage
from .data import (
    RefreshTokenRequest,
    TokenResponse,
    LicenseSecureTokenRequest,
    PresignedUrlPart,
    UploadedPart,
    RecordingSessionStartResponse,
    RecordingSessionUpdateMetadataRequest,
    RecordingSessionUploadFileRequest,
    RecordingSessionUploadUrlRequest,
    RecordingSessionUploadUrlResponse,
    RecordingSessionUploadFileResponse,
    RecordingSessionCompleteFileRequest,
    RecordingSessionCompleteUploadRequest,
    RecordingSessionAbortFileRequest,
    RecordingSessionAbortUploadRequest,
    RecordingSessionUploadStatusResponse,
)
from .request_interceptor import RequestInterceptor, RequestInterceptorDelegate
from ..logging_config import get_logger

logger = get_logger(__name__)


_SESSION_MULTIPART_CHUNK_SIZE = 16 * 1024 * 1024  # 16 MB
_SESSION_MULTIPART_CONCURRENCY = 10
_PART_UPLOAD_MAX_ATTEMPTS = 3
_PART_UPLOAD_TIMEOUT = 600


class _LimitedStream(io.RawIOBase):
    """Readable stream that yields at most `length` bytes from `raw`."""

    def __init__(self, raw: io.BufferedIOBase, length: int):
        super().__init__()
        self._raw = raw
        self._length = length
        self._remaining = length

    def readable(self) -> bool:
        return True

    def read(self, size: int = -1) -> bytes:
        if self._remaining <= 0:
            return b''
        if size is None or size < 0:
            size = self._remaining
        data = self._raw.read(min(size, self._remaining))
        self._remaining -= len(data)
        return data

    def readinto(self, b) -> int:
        data = self.read(len(b))
        n = len(data)
        b[:n] = data
        return n

    def close(self) -> None:
        if not self.closed:
            self._raw.close()
        super().close()


class _CountedChunks:
    """Iterable PUT body with a known length.

    `requests` treats `io.RawIOBase` as a stream and calls `tell()`. IOBase.tell()
    raises UnsupportedOperation, which `super_len` treats as "already consumed",
    so it sends `Transfer-Encoding: chunked`. S3 presigned URLs close that.
    """

    def __init__(
        self,
        stream: io.RawIOBase,
        length: int,
        on_bytes: Optional[Callable[[int], None]] = None,
        chunk_size: int = 256 * 1024,
    ):
        self._stream = stream
        self._length = length
        self._on_bytes = on_bytes
        self._chunk_size = chunk_size

    def __len__(self) -> int:
        return self._length

    def __iter__(self):
        remaining = self._length
        while remaining > 0:
            data = self._stream.read(min(self._chunk_size, remaining))
            if not data:
                break
            remaining -= len(data)
            if self._on_bytes:
                self._on_bytes(len(data))
            yield data


def _as_model(cls):
    return lambda payload: cls.from_json(payload if isinstance(payload, dict) else {})


class MudraServer(RequestInterceptorDelegate):
    """Singleton client for Mudra server API calls"""
    
    _instance: Optional['MudraServer'] = None
    _lock = Lock()
    
    def __new__(cls):
        if cls._instance is None:
            with cls._lock:
                if cls._instance is None:
                    cls._instance = super().__new__(cls)
                    cls._instance._initialized = False
        return cls._instance

    
    def __init__(self):
        if getattr(self, '_initialized', False):
            return
        
        self._auth_storage = AuthStorage()
        self._interceptor = RequestInterceptor(delegate=self)
        self._initialized = True

    
    def get_access_token(self) -> Optional[str]:
        """Get the current access token"""
        token = self._auth_storage.access_token
        return token if token else None

    
    def on_refresh_token_required(self) -> Optional[str]:
        """Handle token refresh when required"""
        data = RefreshTokenRequest(
            email=self._auth_storage.email,
            refresh_token=self._auth_storage.refresh_token
        ).to_json()
        
        try:
            response = self.refresh_token_api_call(data)
            if response is True:
                logger.info("Token refreshed successfully")
                return self._auth_storage.access_token
            return None
        except Exception as e:
            logger.error(f"Error occurred for refreshToken: {e}")
            return None

    
    # API Call Methods
    
    def sign_in_api_call(self, data: Optional[Dict[str, Any]]) -> Any:
        """Sign in API call"""
        return self._make_api_call(
            endpoint=Endpoint.SIGNIN,
            data=data,
            custom_error_messages={
                ResponseCode.PRECONDITION_REQUIRED: "account not activated",
                ResponseCode.FORBIDDEN: "Invalid email address or password",
            }
        )

    
    def refresh_token_api_call(self, data: Optional[Dict[str, Any]]) -> Any:
        """Refresh token API call"""
        return self._make_api_call(
            endpoint=Endpoint.REFRESH_TOKENS,
            data=data,
            response_transformer=lambda _: True
        )

    def start_recording_session_api_call(self) -> RecordingSessionStartResponse:
        """Start a recording session and return its session id"""
        return self._make_api_call(
            endpoint=Endpoint.START_RECORDING_SESSION,
            data=None,
            response_transformer=_as_model(RecordingSessionStartResponse),
        )

    def update_recording_session_metadata_api_call(
        self, data: Optional[Dict[str, Any]]
    ) -> Any:
        """Update recording session metadata"""
        return self._make_api_call(
            endpoint=Endpoint.UPDATE_RECORDING_SESSION_METADATA,
            data=data,
        )

    def get_recording_session_upload_urls_api_call(
        self, data: Optional[Dict[str, Any]]
    ) -> RecordingSessionUploadUrlResponse:
        """Get presigned URLs for recording-session file upload"""
        return self._make_api_call(
            endpoint=Endpoint.RECORDING_SESSION_UPLOAD_URL,
            data=data,
            response_transformer=_as_model(RecordingSessionUploadUrlResponse),
        )

    def complete_recording_session_upload_api_call(
        self, data: Optional[Dict[str, Any]]
    ) -> RecordingSessionUploadStatusResponse:
        """Complete a recording-session multipart upload"""
        return self._make_api_call(
            endpoint=Endpoint.RECORDING_SESSION_COMPLETE_UPLOAD,
            data=data,
            response_transformer=_as_model(RecordingSessionUploadStatusResponse),
        )

    def abort_recording_session_upload_api_call(
        self, data: Optional[Dict[str, Any]]
    ) -> RecordingSessionUploadStatusResponse:
        """Abort a recording-session multipart upload"""
        return self._make_api_call(
            endpoint=Endpoint.RECORDING_SESSION_ABORT_UPLOAD,
            data=data,
            response_transformer=_as_model(RecordingSessionUploadStatusResponse),
        )

    def start_upload(
        self,
        app: Dict[str, Any],
        general: Dict[str, Any],
        additional_info: Optional[Dict[str, Any]] = None,
    ) -> str:
        """Start a recording session and write app/general metadata. Returns session id."""
        response = self.start_recording_session_api_call()
        self.update_recording_session_metadata_api_call(
            RecordingSessionUpdateMetadataRequest(
                session_id=response.session_id,
                parameters={
                    'app': app,
                    'general': general,
                    'additional_info': additional_info or {},
                },
            ).to_json()
        )
        return response.session_id

    def upload_data(
        self,
        session_id: str,
        input_info: Dict[str, Any],
        file_paths: List[str],
        on_progress: Optional[Callable[[int, int, float, str], None]] = None,
    ) -> None:
        """Attach input metadata and upload local files into the recording session."""
        if not file_paths:
            raise ValueError('No files to upload')
        # Check before _upload_session_payload writes the input metadata, so a
        # bad path doesn't leave an input with no files on the session.
        for file_path in file_paths:
            if not Path(file_path).is_file():
                raise FileNotFoundError(f'File not found: {file_path}')
        self._upload_session_payload(
            session_id,
            input_info,
            file_paths=file_paths,
            on_progress=on_progress,
        )

    def upload_json_data(
        self,
        session_id: str,
        input_info: Dict[str, Any],
        json_recording: str,
        on_progress: Optional[Callable[[int, int, float, str], None]] = None,
    ) -> None:
        """Upload recording JSON as an in-memory stream (no temp file)."""
        if not json_recording or json_recording == 'null':
            raise ValueError('No recording JSON to upload')
        self._upload_session_payload(
            session_id,
            input_info,
            memory_files=[('recording_session.json', json_recording.encode('utf-8'))],
            on_progress=on_progress,
        )

    
    def is_email_available_api_call(self, data: Optional[Dict[str, Any]]) -> Any:
        """Check if email is available"""
        return self._make_api_call(
            endpoint=Endpoint.IS_EMAIL_AVAILABLE,
            data=data,
            custom_error_messages={
                ResponseCode.PRECONDITION_REQUIRED: "account not activated",
                ResponseCode.CONFLICT: "This email address is already in use.",
                ResponseCode.FORBIDDEN: "Invalid email address or password",
            }
        )

    
    def sign_up_api_call(self, data: Optional[Dict[str, Any]]) -> Any:
        """Sign up API call"""
        return self._make_api_call(
            endpoint=Endpoint.REGISTER_NEW_USER,
            data=data,
            custom_error_messages={
                ResponseCode.PRECONDITION_REQUIRED: "account not activated",
            }
        )

    
    def email_verification_api_call(self, data: Optional[Dict[str, Any]]) -> Any:
        """Email verification API call"""
        return self._make_api_call(
            endpoint=Endpoint.EMAIL_VERIFICATION,
            data=data,
            custom_error_messages={
                ResponseCode.PRECONDITION_REQUIRED: "account not activated",
                ResponseCode.FORBIDDEN: "Invalid email address or password",
                ResponseCode.ALREADY_REPORTED: "User already verified.",
            }
        )

    
    def get_reset_password_email_api_call(self, data: Optional[Dict[str, Any]]) -> Any:
        """Get reset password email API call"""
        return self._make_api_call(
            endpoint=Endpoint.GET_RESET_PASSWORD_EMAIL,
            data=data,
            custom_error_messages={
                ResponseCode.NOT_FOUND: "We couldn't find an account for this email",
            }
        )

    
    def reset_password_api_call(self, data: Optional[Dict[str, Any]]) -> Any:
        """Reset password API call"""
        return self._make_api_call(
            endpoint=Endpoint.RESET_PASSWORD,
            data=data,
            custom_error_messages={
                ResponseCode.NOT_FOUND: "The temporary password you entered is incorrect",
                ResponseCode.NOT_ACCEPTABLE: "The temporary password you entered is incorrect",
            }
        )

    
    def google_signin_api_call(self, data: Optional[Dict[str, Any]]) -> Any:
        """Google sign in API call"""
        return self._make_api_call(
            endpoint=Endpoint.GOOGLE_SIGNIN,
            data=data,
            custom_error_messages={
                ResponseCode.PRECONDITION_REQUIRED: "account not activated",
                ResponseCode.FORBIDDEN: "Invalid email address or password",
            }
        )

    def apple_signin_api_call(self, data: Optional[Dict[str, Any]]) -> Any:
        """Apple sign in API call"""
        return self._make_api_call(
            endpoint=Endpoint.APPLE_SIGNIN,
            data=data,
            custom_error_messages={
                ResponseCode.PRECONDITION_REQUIRED: "account not activated",
                ResponseCode.FORBIDDEN: "Invalid email address or password",
            }
        )

    def get_accept_terms_api_call(self, data: Optional[Dict[str, Any]]) -> Any:
        """Get accept terms API call"""
        return self._make_api_call(
            endpoint=Endpoint.GET_ACCEPT_TERMS,
            data=data
        )

    
    def set_accept_terms_api_call(self, data: Optional[Dict[str, Any]]) -> Any:
        """Set accept terms API call"""
        return self._make_api_call(
            endpoint=Endpoint.SET_ACCEPT_TERMS,
            data=data,
            response_transformer=lambda _: True
        )

    
    def get_user_info_api_call(self, data: Optional[Dict[str, Any]]) -> Any:
        """Get user info API call"""
        return self._make_api_call(
            endpoint=Endpoint.GET_USER_INFO,
            data=data
        )

    
    def upload_logging(self, file_name: str, log_file_path: Optional[str] = None) -> str:
        """Upload logging file"""
        if log_file_path is None:
            # Default log file location
            home_dir = Path.home()
            log_file_path = home_dir / '.mudra_sdk' / 'mudra_logger.txt'
        
        log_file = Path(log_file_path)
        if not log_file.exists():
            raise FileNotFoundError(f"Log file does not exist at path: {log_file_path}")
        
        with open(log_file, 'rb') as f:
            file_data = f.read()
        
        url = Endpoint.UPLOAD_LOGGING.get_url()
        
        try:
            files = {'file': (file_name, file_data, 'text/plain')}
            response = self._interceptor.request(
                method=HttpMethod.POST.value,
                url=url,
                files=files
            )
            
            if self._is_success_status_code(response.status_code):
                logger.info("Log file uploaded successfully")
                return "Log file uploaded successfully"
            else:
                error_msg = self._handle_api_error(response.status_code, {})
                raise HTTPError(error_msg)
        except Exception as e:
            raise HTTPError(f"Failed to upload log file: {e}") from e

    
    def download_preset(self, data: str) -> Any:
        """Download preset"""
        url = Endpoint.DOWNLOAD_PRESET.get_url()
        try:
            response = self._interceptor.request(
                method=HttpMethod.POST.value,
                url=url,
                json_data=json.loads(data) if isinstance(data, str) else data,
                headers={'Content-Type': 'application/json'}
            )
            
            if self._is_success_status_code(response.status_code):
                return response.json()
            else:
                error_msg = self._handle_api_error(response.status_code, {})
                raise HTTPError(error_msg)
        except Exception as e:
            raise HTTPError(f"Failed to download preset: {e}") from e

    
    def upload_preset(self, data: str) -> Any:
        """Upload preset"""
        url = Endpoint.UPLOAD_PRESET.get_url()
        try:
            response = self._interceptor.request(
                method=HttpMethod.POST.value,
                url=url,
                json_data=json.loads(data) if isinstance(data, str) else data,
                headers={'Content-Type': 'application/json'}
            )
            
            if self._is_success_status_code(response.status_code):
                return response.json()
            else:
                error_msg = self._handle_api_error(response.status_code, {})
                raise HTTPError(error_msg)
        except Exception as e:
            raise HTTPError(f"Failed to upload preset: {e}") from e

    def upload_recording_session_files(
        self,
        file_paths: List[str],
        *,
        session_id: str,
        input_name: str,
        on_progress: Optional[Callable[[int, int, float, str], None]] = None,
        memory_files: Optional[List[tuple]] = None,
    ) -> None:
        """
        Upload files for a recording session via multipart (16 MB chunks, 10-way).
        `memory_files` is a list of (file_name, payload_bytes) uploaded through io streams.
        On failure, calls data/recordingSession/abortUpload before re-raising.
        """
        sources: List[Dict[str, Any]] = []
        for file_path in file_paths:
            path = Path(file_path)
            if not path.is_file():
                raise FileNotFoundError(f'File not found: {file_path}')
            sources.append({
                'file_name': path.name,
                'file_size': path.stat().st_size,
                'open_range': lambda offset, length, p=str(path): self._open_file_range(p, offset, length),
            })
        for file_name, payload in memory_files or []:
            sources.append({
                'file_name': file_name,
                'file_size': len(payload),
                'open_range': lambda offset, length, data=payload: self._open_bytes_range(data, offset, length),
            })
        if not sources:
            raise ValueError('No files to upload')

        total_files = len(sources)
        upload_file_requests = [
            RecordingSessionUploadFileRequest(
                file_name=source['file_name'],
                part_count=self._part_count_for_file(source['file_size']),
            )
            for source in sources
        ]
        url_response = self.get_recording_session_upload_urls_api_call(
            RecordingSessionUploadUrlRequest(
                session_id=session_id,
                input_name=input_name,
                files=upload_file_requests,
            ).to_json()
        )
        abort_files = [
            RecordingSessionAbortFileRequest(
                object_key=file.object_key,
                upload_id=file.upload_id,
            )
            for file in url_response.files
        ]

        def notify(file_index: int, percent: float, status: str) -> None:
            if on_progress:
                on_progress(file_index, total_files, percent, status)

        try:
            complete_files: List[RecordingSessionCompleteFileRequest] = []
            for i, source in enumerate(sources):
                file_index = i + 1
                server_file = self._match_session_upload_file(
                    url_response.files, source['file_name'], i
                )
                uploaded_parts = self._upload_source_multipart(
                    file_name=source['file_name'],
                    file_size=source['file_size'],
                    open_range=source['open_range'],
                    presigned_url_parts=server_file.parts,
                    on_progress=(
                        None
                        if on_progress is None
                        else lambda sent, total, idx=file_index: notify(
                            idx,
                            (sent / total) * 100.0 if total > 0 else 0.0,
                            f'Uploading file {idx} of {total_files}',
                        )
                    ),
                )
                complete_files.append(
                    RecordingSessionCompleteFileRequest(
                        object_key=server_file.object_key,
                        upload_id=server_file.upload_id,
                        parts=uploaded_parts,
                    )
                )

            notify(total_files, -1.0, 'Completing upload...')
            complete_response = self.complete_recording_session_upload_api_call(
                RecordingSessionCompleteUploadRequest(
                    session_id=session_id,
                    name=input_name,
                    files=complete_files,
                ).to_json()
            )
            logger.debug(
                f'recording session complete upload response : {complete_response.status}'
            )
        except Exception as error:
            logger.error(f'Exception during recording session multipart upload: {error}')
            self._abort_recording_session_upload(session_id, input_name, abort_files)
            raise

    
    def get_firmware_version_details_api_call(self, data: Optional[Dict[str, Any]]) -> Any:
        """Get firmware version details API call"""
        return self._make_api_call(
            endpoint=Endpoint.FIRMWARE_VERSION_DETAILS,
            data=data
        )

    
    def get_latest_firmware_version_list_api_call(self, data: Optional[Dict[str, Any]]) -> Any:
        """Get latest firmware version list API call"""
        return self._make_api_call(
            endpoint=Endpoint.LATEST_FIRMWARE_VERSION_LIST,
            data=data
        )

    def upload_fuel_gauge_reset(self, data: Optional[Dict[str, Any]]) -> Any:
        """Upload fuel gauge reset API call"""
        return self._make_api_call(
            endpoint=Endpoint.UPLOAD_FUEL_GAUGE_RESET,
            data=data
        )

    
    def is_fuel_gauge_reset_done_api_call(self) -> Any:
        """Check if fuel gauge reset is done"""
        return self._make_api_call(
            endpoint=Endpoint.IS_FUEL_GAUGE_RESET_DONE,
            data=None,
            custom_error_messages={
                ResponseCode.UNAUTHORIZED: "Failed : Unauthorized",
                ResponseCode.NOT_ACCEPTABLE: "Failed : notAcceptable",
                ResponseCode.CLIENT_TIMEOUT: "Low internet connectivity. Please check the connection and try again",
                ResponseCode.NOT_CONNECTED_TO_INTERNET: "No internet connectivity. Please check the connection and try again",
            }
        )

    
    def upload_current_hand(self, data: Optional[str]) -> Any:
        """Upload current hand API call"""
        return self._make_api_call(
            endpoint=Endpoint.UPLOAD_CURRENT_HAND,
            data=data
        )

    
    def set_user_check_point_api_call(self, data: Optional[Dict[str, Any]]) -> Any:
        """Set user checkpoint API call"""
        return self._make_api_call(
            endpoint=Endpoint.SET_USER_CHECK_POINT,
            data=data,
            custom_error_messages={
                ResponseCode.UNAUTHORIZED: "Failed : Unauthorized",
                ResponseCode.NOT_ACCEPTABLE: "Failed : notAcceptable",
            }
        )

    
    def set_advanced_practice_finished_api_call(self) -> Any:
        """Set advanced practice finished API call"""
        return self._make_api_call(
            endpoint=Endpoint.SET_ADVANCED_PRACTICE_FINISHED,
            data=None,
            custom_error_messages={
                ResponseCode.UNAUTHORIZED: "Failed : Unauthorized",
                ResponseCode.NOT_ACCEPTABLE: "Failed : notAcceptable",
            }
        )

    
    def get_advanced_gesture_status_api_call(self) -> Any:
        """Get advanced gesture status API call"""
        return self._make_api_call(
            endpoint=Endpoint.GET_ADVANCED_GESTURE_STATUS,
            data=None
        )

    
    def set_advanced_gesture_status_api_call(self, data: Optional[Dict[str, Any]]) -> Any:
        """Set advanced gesture status API call"""
        return self._make_api_call(
            endpoint=Endpoint.SET_ADVANCED_GESTURE_STATUS,
            data=data,
            custom_error_messages={
                ResponseCode.UNAUTHORIZED: "Failed : Unauthorized",
                ResponseCode.NOT_ACCEPTABLE: "Failed : notAcceptable",
            }
        )

    
    def set_user_device_info_api_call(self, data: Optional[Dict[str, str]]) -> Any:
        """Set user device info API call"""
        return self._make_api_call(
            endpoint=Endpoint.SET_USER_DEVICE_INFO,
            data=data,
            custom_error_messages={
                ResponseCode.UNAUTHORIZED: "Failed : Unauthorized",
                ResponseCode.NOT_ACCEPTABLE: "Failed : notAcceptable",
            }
        )

    
    def set_serial_number_api_call(self, data: Optional[Dict[str, str]]) -> Any:
        """Set serial number API call"""
        return self._make_api_call(
            endpoint=Endpoint.SET_SERIAL_NUMBER,
            data=data,
            custom_error_messages={
                ResponseCode.UNAUTHORIZED: "Failed : Unauthorized",
                ResponseCode.NOT_ACCEPTABLE: "Failed : notAcceptable",
            }
        )

    
    def change_name_api_call(self, data: Optional[Dict[str, Any]]) -> Any:
        """Change name API call"""
        return self._make_api_call(
            endpoint=Endpoint.CHANGE_NAME,
            data=data,
            custom_error_messages={
                ResponseCode.UNAUTHORIZED: "Failed : Unauthorized",
            }
        )

    
    def change_password_api_call(self, data: Optional[Dict[str, Any]]) -> Any:
        """Change password API call"""
        return self._make_api_call(
            endpoint=Endpoint.CHANGE_PASSWORD,
            data=data,
            custom_error_messages={
                ResponseCode.BAD_REQUEST: "The current password you entered is incorrect",
            }
        )

    
    def delete_account_api_call(self, data: Optional[Dict[str, Any]]) -> Any:
        """Delete account API call"""
        return self._make_api_call(
            endpoint=Endpoint.DELETE_ACCOUNT,
            data=data
        )

    
    def change_permission_level_api_call(self, data: Optional[Dict[str, Any]]) -> Any:
        """Change permission level API call"""
        return self._make_api_call(
            endpoint=Endpoint.CHANGE_PERMISSION_LEVEL,
            data=data,
            custom_error_messages={
                ResponseCode.BAD_REQUEST: "Failed : Bad Request",
            }
        )


    def get_pro_license(self, serial: Optional[str] = None) -> Optional[bytes]:
        """Fetch the server-issued device-license token (POST license/getLicense).
        One method for Mudra Pro and Mudra Ultimate: pass the device's
        ``serial`` (13 or 15 characters) and the server mints an 80-byte token
        carrying its last 5 digits, which the device binds on; a serial that
        doesn't end in 5 digits is rejected. Omit it for an all-zero wildcard
        token that any device accepts. Returns the opaque token bytes to relay
        to the device, or None if the server returned no token."""
        body: Dict[str, Any] = {"encryptionMethod": "PRO"}
        if serial:
            body["serial"] = serial
        resp = self._make_api_call(endpoint=Endpoint.LICENSE_SECURE_TOKEN, data=body)
        tok = resp.get("token") if isinstance(resp, dict) else None
        return bytes(tok) if tok else None

    def open_recording_header(self, header: bytes) -> bytes:
        """POST recordings/openHeader on the recording-decrypt host (dev
        only). Given the crypto header sliced from an encrypted SD
        recording (141 or 157 bytes),
        the server resolves it into the 32-byte file_key needed to decrypt
        the recording's body, after checking it against the caller's own
        signed `uref`. This SDK holds no key material of its own and does
        no unsealing itself -- that's the whole point of this call.

        Raises ValueError for a malformed header (wrong length), or
        HTTPError with the server's error code/message on failure --
        notably 400 bad_header/invalid_point, 403 no_recording_ref (caller
        never signed in) / user_id_mismatch (wrong account, or a recording
        tied to someone else's uref), 503 no_decrypt_key (server-side
        deployment gap, not a bad file), 401 (no/expired session -- sign in
        again). The exact JSON error-body field names below (``code``/
        ``message``) are this SDK's best-effort parsing -- verify against
        the live service and adjust if it differs."""
        if len(header) not in (141, 157):
            raise ValueError(f"header must be 141 or 157 bytes, got {len(header)}")

        url = Endpoint.OPEN_HEADER.get_url()
        try:
            response = self._interceptor.request(
                method=HttpMethod.POST.value,
                url=url,
                json_data={"header": base64.b64encode(header).decode("ascii")},
            )
        except RequestException as e:
            if isinstance(e, requests.exceptions.Timeout):
                raise HTTPError(self._handle_api_error(ResponseCode.CLIENT_TIMEOUT.value)) from e
            if isinstance(e, requests.exceptions.ConnectionError):
                raise HTTPError(self._handle_api_error(ResponseCode.NOT_CONNECTED_TO_INTERNET.value)) from e
            raise HTTPError(self._handle_api_error(ResponseCode.UNKNOWN.value)) from e

        if self._is_success_status_code(response.status_code):
            data = response.json()
            file_key_b64 = data.get("fileKey") if isinstance(data, dict) else None
            if not file_key_b64:
                raise HTTPError("openHeader response missing fileKey")
            return base64.b64decode(file_key_b64)

        try:
            body = response.json()
        except ValueError:
            body = {}
        code = body.get("code") if isinstance(body, dict) else None
        message = body.get("message") if isinstance(body, dict) else None
        detail = f"{code}: {message}" if code or message else (response.text or "").strip()[:500]
        raise HTTPError(f"openHeader failed ({response.status_code}) {detail}".strip())

    def send_security_number_api_call(self, securityNumber: int) -> Optional[bytes]:
        """Call license secure token API with value. Returns token as bytes or None."""
        try:
            request = LicenseSecureTokenRequest(securityNumber=securityNumber)
            response = self._make_api_call(
                endpoint=Endpoint.LICENSE_SECURE_TOKEN,
                data=request.to_json(),
            )
            if isinstance(response, dict) and 'token' in response:
                token_list = response.get('token')
                if token_list is not None:
                    return bytes(int(x) for x in token_list)
            return None
        except Exception as e:
            logger.error(f"Failed to call license secure token API: {e}")
            return None

    def download_firmware(self, version: str) -> str:
        """Download firmware file"""
        url = Endpoint.DOWNLOAD_FIRMWARE.get_url().replace("version", version).strip()
        
        home_dir = Path.home()
        temp_dir = home_dir / '.mudra_sdk' / 'temp'
        temp_dir.mkdir(parents=True, exist_ok=True)
        file_path = temp_dir / 'firmware.zip'
        
        try:
            response = self._interceptor.request(
                method=HttpMethod.GET.value,
                url=url,
                timeout=60  # Longer timeout for downloads
            )
            
            if self._is_success_status_code(response.status_code):
                with open(file_path, 'wb') as f:
                    f.write(response.content)
                logger.info(f'Download completed: {file_path}')
                return str(file_path)
            else:
                error_msg = self._handle_api_error(response.status_code, {})
                raise HTTPError(error_msg)
        except Exception as e:
            raise HTTPError(f"Failed to download firmware: {e}") from e

    
    def fetch_version_data(self) -> Optional[Dict[str, Any]]:
        """Fetch version data"""
        try:
            return self._make_api_call(
                endpoint=Endpoint.GET_MUDRA_LINK_RELEASE_VERSIONS,
                data=None,
                response_transformer=lambda data: json.loads(data) if isinstance(data, str) else data
            )
        except Exception as e:
            logger.error(f"Error occurred getting version info: {e}")
            return None

    ### ----------------------- Private Methods ----------------------- ###

    def _is_success_status_code(self, status_code: Optional[int]) -> bool:
        """Check if status code indicates success"""
        return status_code in [
            ResponseCode.OK.value,
            ResponseCode.CREATED.value,
            ResponseCode.ACCEPTED.value,
            ResponseCode.NO_CONTENT.value,
        ]

    def _response_payload(self, response: requests.Response) -> Any:
        """Parse a JSON body; empty / 204 responses are treated as no payload."""
        text = (response.text or '').strip()
        if not text:
            return None
        try:
            return json.loads(text)
        except json.JSONDecodeError as e:
            raise HTTPError(
                f'Invalid JSON response ({response.status_code}): {text[:300]}'
            ) from e


    def _requires_token_storage(self, endpoint: Endpoint) -> bool:
        """Check if endpoint requires token storage after response"""
        return endpoint in [
            Endpoint.SIGNIN,
            Endpoint.REFRESH_TOKENS,
            Endpoint.GOOGLE_SIGNIN,
            Endpoint.APPLE_SIGNIN,
        ]


    def _store_tokens_from_response(self, data: Dict[str, Any], request_data: Optional[Dict[str, Any]]):
        """Store tokens from response data"""
        email_value = request_data.get('email') if request_data else None
        if email_value is not None and email_value != '':
            self._auth_storage.email = email_value

        token_response = TokenResponse.from_json(data)
        self._auth_storage.access_token = token_response.access_token
        self._auth_storage.refresh_token = token_response.refresh_token


    def _handle_api_error(self, error_code: int, custom_error_messages: Dict[ResponseCode, str] = None) -> str:
        """Handle API errors and return appropriate error message"""
        if custom_error_messages is None:
            custom_error_messages = {}

        try:
            response_code = ResponseCode(error_code)
        except ValueError:
            response_code = ResponseCode.UNKNOWN

        # Check for custom error messages
        if response_code in custom_error_messages:
            return custom_error_messages[response_code]

        # Handle common error cases
        error_messages = {
            ResponseCode.CLIENT_TIMEOUT: "Low internet connectivity. Please check the connection and try again",
            ResponseCode.NOT_CONNECTED_TO_INTERNET: "No internet connectivity. Please check the connection and try again",
            ResponseCode.INTERNAL_SERVER_ERROR: "Something went wrong. Contact support@mudra-band.com",
            ResponseCode.UNAUTHORIZED: "Failed : Unauthorized",
            ResponseCode.FORBIDDEN: "Access forbidden. You don't have permission to access this resource",
            ResponseCode.NOT_ACCEPTABLE: "Failed : notAcceptable",
            ResponseCode.NOT_FOUND: "Resource not found",
            ResponseCode.METHOD_NOT_ALLOWED: "Method not allowed for this resource",
            ResponseCode.REQUEST_TIMEOUT: "Request timed out. Please try again",
            ResponseCode.BAD_REQUEST: "Bad request",
            ResponseCode.CONFLICT: "Conflict with existing resource",
            ResponseCode.GONE: "The requested resource is no longer available",
            ResponseCode.UNPROCESSABLE_ENTITY: "Invalid request data. Please check your input",
            ResponseCode.TOO_MANY_REQUESTS: "Too many requests. Please wait before trying again",
            ResponseCode.PRECONDITION_REQUIRED: "Precondition required for this operation",
            ResponseCode.NOT_IMPLEMENTED: "This feature is not implemented yet",
            ResponseCode.BAD_GATEWAY: "Bad gateway error. Please try again later",
            ResponseCode.SERVICE_UNAVAILABLE: "Service temporarily unavailable. Please try again later",
            ResponseCode.GATEWAY_TIMEOUT: "Gateway timeout. Please try again later",
            ResponseCode.ALREADY_REPORTED: "Resource already exists",
        }

        return error_messages.get(response_code, "Unrecognized problem.")


    def _make_api_call(
        self,
        endpoint: Endpoint,
        data: Optional[Dict[str, Any]] = None,
        custom_error_messages: Optional[Dict[ResponseCode, str]] = None,
        response_transformer: Optional[Callable] = None
    ) -> Any:
        """Generic API call wrapper"""
        url = endpoint.get_url()
        method = endpoint.method.value

        # Handle query parameters for GET requests
        if method == HttpMethod.GET.value and data:
            url = self._get_parameterized_url(endpoint, data)

        try:
            if method == HttpMethod.GET.value:
                response = self._interceptor.request(method=method, url=url, headers={'Content-Type': 'application/json'})
            elif method == HttpMethod.POST.value:
                response = self._interceptor.request(method=method, url=url, json_data=data)
            elif method == HttpMethod.PUT.value:
                response = self._interceptor.request(method=method, url=url, json_data=data)
            else:
                raise ValueError(f"Unsupported HTTP method: {method}")

            if self._is_success_status_code(response.status_code):
                response_data = self._response_payload(response)
                if self._requires_token_storage(endpoint):
                    self._store_tokens_from_response(
                        response_data if isinstance(response_data, dict) else {},
                        data,
                    )
                if response_transformer:
                    return response_transformer(response_data)
                return response_data
            else:
                body_preview = (response.text or '').strip()[:300]
                error_msg = self._handle_api_error(response.status_code, custom_error_messages)
                if body_preview:
                    error_msg = f'{error_msg} ({response.status_code}): {body_preview}'
                logger.error(f'API {method} {url} failed: {response.status_code} {body_preview}')
                raise HTTPError(error_msg)

        except HTTPError:
            raise
        except RequestException as e:
            if isinstance(e, requests.exceptions.Timeout):
                error_msg = self._handle_api_error(ResponseCode.CLIENT_TIMEOUT.value, custom_error_messages)
            elif isinstance(e, requests.exceptions.ConnectionError):
                error_msg = self._handle_api_error(ResponseCode.NOT_CONNECTED_TO_INTERNET.value, custom_error_messages)
            else:
                error_msg = self._handle_api_error(ResponseCode.UNKNOWN.value, custom_error_messages)
            raise HTTPError(error_msg) from e
        except Exception as e:
            error_msg = self._handle_api_error(ResponseCode.UNKNOWN.value, custom_error_messages)
            raise HTTPError(error_msg) from e


    def _get_parameterized_url(self, endpoint: Endpoint, data: Optional[Dict[str, Any]]) -> str:
        """Build URL with query parameters"""
        url = endpoint.get_url()

        query_param_map = {
            Endpoint.FIRMWARE_VERSION_DETAILS: [{'key': 'version', 'value': data.get('version') if data else None}],
            Endpoint.GET_USER_INFO: [{'key': 'application', 'value': data.get('application') if data else None}],
            Endpoint.LATEST_FIRMWARE_VERSION_LIST: [
                {'key': 'ProdOrDev', 'value': data.get('ProdorDev') if data else None},
                {'key': 'limit', 'value': data.get('limit') if data else None}
            ],
            Endpoint.GET_ACCEPT_TERMS: [{'key': 'signInType', 'value': data.get('signInType') if data else None}],
            Endpoint.SET_ACCEPT_TERMS: [{'key': 'signInType', 'value': data.get('signInType') if data else None}],
        }

        params = query_param_map.get(endpoint)
        if params:
            query_params = []
            for param in params:
                value = param['value']
                if value is not None and value != '':
                    query_params.append(f"{param['key']}={value}")
            if query_params:
                url = f"{url}?{'&'.join(query_params)}"

        return url

    def _upload_session_payload(
        self,
        session_id: str,
        input_info: Dict[str, Any],
        file_paths: Optional[List[str]] = None,
        memory_files: Optional[List[tuple]] = None,
        on_progress: Optional[Callable[[int, int, float, str], None]] = None,
    ) -> None:
        self.update_recording_session_metadata_api_call(
            RecordingSessionUpdateMetadataRequest(
                session_id=session_id,
                parameters={'inputs': [input_info]},
            ).to_json()
        )
        self.upload_recording_session_files(
            file_paths or [],
            session_id=session_id,
            input_name=str(input_info.get('name') or ''),
            on_progress=on_progress,
            memory_files=memory_files,
        )


    @staticmethod
    def _part_count_for_file(file_size: int) -> int:
        if file_size <= _SESSION_MULTIPART_CHUNK_SIZE:
            return 1
        return (file_size + _SESSION_MULTIPART_CHUNK_SIZE - 1) // _SESSION_MULTIPART_CHUNK_SIZE

    @staticmethod
    def _part_length(file_size: int, part_index: int) -> int:
        remaining = file_size - part_index * _SESSION_MULTIPART_CHUNK_SIZE
        if remaining <= 0:
            return 0
        return min(remaining, _SESSION_MULTIPART_CHUNK_SIZE)

    @staticmethod
    def _content_type_for_file(file_name: str) -> str:
        ext = os.path.splitext(file_name)[1].lower()
        if ext == '.mp4':
            return 'video/mp4'
        if ext == '.json':
            return 'application/json'
        return 'application/octet-stream'

    @staticmethod
    def _is_retryable_part_upload_error(error: BaseException) -> bool:
        if isinstance(error, (requests.exceptions.ConnectionError, requests.exceptions.Timeout)):
            return True
        text = str(error)
        return (
            'Result too large' in text
            or 'errno = 34' in text
            or 'Connection reset' in text
            or 'Broken pipe' in text
            or 'Connection aborted' in text
            or 'RemoteDisconnected' in text
        )

    @staticmethod
    def _open_file_range(path: str, offset: int, length: int) -> io.RawIOBase:
        raw = open(path, 'rb')
        raw.seek(offset)
        return _LimitedStream(raw, length)

    @staticmethod
    def _open_bytes_range(payload: bytes, offset: int, length: int) -> io.RawIOBase:
        buf = io.BytesIO(payload)
        buf.seek(offset)
        return _LimitedStream(buf, length)

    def _upload_part_once(
        self,
        part: PresignedUrlPart,
        open_range: Callable[[int, int], io.RawIOBase],
        offset: int,
        length: int,
        *,
        content_type: str,
        on_bytes: Optional[Callable[[int], None]] = None,
    ) -> UploadedPart:
        stream = open_range(offset, length)
        try:
            body: Any = b'' if length == 0 else _CountedChunks(stream, length, on_bytes)
            response = requests.put(
                part.url,
                data=body,
                headers={
                    'Content-Type': content_type,
                    'Content-Length': str(length),
                },
                allow_redirects=False,
                timeout=_PART_UPLOAD_TIMEOUT,
            )
        finally:
            stream.close()

        if not self._is_success_status_code(response.status_code):
            body_preview = (response.text or '').strip()[:200]
            raise HTTPError(
                f'Multipart upload failed for part {part.part_number}: '
                f'{response.status_code} {body_preview}'.strip()
            )
        etag = response.headers.get('ETag') or response.headers.get('etag') or ''
        return UploadedPart(part_number=part.part_number, etag=etag)

    def _upload_part(
        self,
        part: PresignedUrlPart,
        open_range: Callable[[int, int], io.RawIOBase],
        offset: int,
        length: int,
        *,
        content_type: str,
        on_bytes: Optional[Callable[[int], None]] = None,
    ) -> UploadedPart:
        last_error: Optional[BaseException] = None
        for attempt in range(1, _PART_UPLOAD_MAX_ATTEMPTS + 1):
            attempt_bytes = 0

            def _count(delta: int) -> None:
                nonlocal attempt_bytes
                attempt_bytes += delta
                if on_bytes:
                    on_bytes(delta)

            try:
                return self._upload_part_once(
                    part,
                    open_range,
                    offset,
                    length,
                    content_type=content_type,
                    on_bytes=_count,
                )
            except Exception as error:
                if attempt_bytes > 0 and on_bytes:
                    on_bytes(-attempt_bytes)
                last_error = error
                if not self._is_retryable_part_upload_error(error) or attempt == _PART_UPLOAD_MAX_ATTEMPTS:
                    raise
                logger.warning(f'Part {part.part_number} attempt {attempt} failed, retrying: {error}')
                time.sleep(0.2 * attempt)
        raise HTTPError(
            f'Multipart upload failed for part {part.part_number}: {last_error}'
        )

    def _upload_stream_in_batches(
        self,
        open_range: Callable[[int, int], io.RawIOBase],
        sorted_parts: List[PresignedUrlPart],
        file_size: int,
        *,
        content_type: str,
        on_progress: Optional[Callable[[int, int], None]] = None,
    ) -> List[UploadedPart]:
        results: List[UploadedPart] = []
        bytes_sent = 0
        progress_lock = Lock()
        last_emit_ms = 0.0

        def emit_progress(*, force: bool = False) -> None:
            nonlocal last_emit_ms
            if on_progress is None or file_size <= 0:
                return
            now = time.monotonic() * 1000.0
            if not force and bytes_sent < file_size and now - last_emit_ms < 80:
                return
            last_emit_ms = now
            on_progress(min(max(bytes_sent, 0), file_size), file_size)

        emit_progress(force=True)

        worker_count = min(_SESSION_MULTIPART_CONCURRENCY, len(sorted_parts)) or 1
        with ThreadPoolExecutor(max_workers=worker_count) as executor:
            for batch_start in range(0, len(sorted_parts), _SESSION_MULTIPART_CONCURRENCY):
                batch_end = min(batch_start + _SESSION_MULTIPART_CONCURRENCY, len(sorted_parts))
                batch_parts = sorted_parts[batch_start:batch_end]

                def _on_bytes(delta: int) -> None:
                    nonlocal bytes_sent
                    with progress_lock:
                        bytes_sent += delta
                        emit_progress(force=delta < 0)

                futures = [
                    executor.submit(
                        self._upload_part,
                        batch_parts[i],
                        open_range,
                        (batch_start + i) * _SESSION_MULTIPART_CHUNK_SIZE,
                        self._part_length(file_size, batch_start + i),
                        content_type=content_type,
                        on_bytes=_on_bytes,
                    )
                    for i in range(len(batch_parts))
                ]
                for fut in as_completed(futures):
                    results.append(fut.result())
                emit_progress(force=True)

        return results

    def _upload_source_multipart(
        self,
        *,
        file_name: str,
        file_size: int,
        open_range: Callable[[int, int], io.RawIOBase],
        presigned_url_parts: List[PresignedUrlPart],
        on_progress: Optional[Callable[[int, int], None]] = None,
    ) -> List[UploadedPart]:
        sorted_parts = sorted(presigned_url_parts, key=lambda p: p.part_number)
        required_parts = self._part_count_for_file(file_size)
        if len(sorted_parts) < required_parts:
            raise HTTPError(
                f'Not enough presigned URLs: {len(sorted_parts)} for {required_parts} parts'
            )
        results = self._upload_stream_in_batches(
            open_range,
            sorted_parts,
            file_size,
            content_type=self._content_type_for_file(file_name),
            on_progress=on_progress,
        )
        results.sort(key=lambda p: p.part_number)
        return results

    @staticmethod
    def _match_session_upload_file(
        files: List[RecordingSessionUploadFileResponse],
        file_name: str,
        index: int,
    ) -> RecordingSessionUploadFileResponse:
        for file in files:
            if file.file_name == file_name:
                return file
        if index < len(files):
            return files[index]
        raise HTTPError(f'No upload URLs returned for file: {file_name}')

    def _abort_recording_session_upload(
        self,
        session_id: str,
        input_name: str,
        abort_files: List[RecordingSessionAbortFileRequest],
    ) -> None:
        if not abort_files:
            logger.debug('Skip abort upload: no files received uploadIds')
            return
        try:
            abort_response = self.abort_recording_session_upload_api_call(
                RecordingSessionAbortUploadRequest(
                    session_id=session_id,
                    name=input_name,
                    files=abort_files,
                ).to_json()
            )
            logger.debug(
                'abort recording session upload response: '
                f'sessionId={abort_response.session_id}, status={abort_response.status}'
            )
        except Exception as abort_error:
            logger.error(f'Abort recording session upload failed: {abort_error}')
