"""
Data models for API requests and responses
"""

from typing import Dict, Any, Optional
from dataclasses import dataclass
import json


@dataclass
class SigninRequest:
    """Sign in request data model"""
    email: str
    password: str
    platform: str
    application: str

    def to_json(self) -> Dict[str, str]:
        return {
            'application': self.application,
            'email': self.email,
            'password': self.password,
            'platform': self.platform,
        }


@dataclass
class ChangeNameRequest:
    """Change name request data model"""
    first_name: str
    last_name: str

    def to_json(self) -> Dict[str, str]:
        return {
            'firstName': self.first_name,
            'lastName': self.last_name,
        }


# ==================== Recording Session Multipart ====================


@dataclass
class PresignedUrlPart:
    """Single presigned URL entry for a multipart upload part"""
    part_number: int
    url: str

    @classmethod
    def from_json(cls, data: Dict[str, Any]) -> 'PresignedUrlPart':
        return cls(
            part_number=data.get('partNumber', 0),
            url=data.get('url', ''),
        )

    def to_json(self) -> Dict[str, Any]:
        return {'partNumber': self.part_number, 'url': self.url}


@dataclass
class UploadedPart:
    """Single part result from multipart upload (partNumber + etag from S3 response)"""
    part_number: int
    etag: str

    def to_json(self) -> Dict[str, Any]:
        return {'partNumber': self.part_number, 'etag': self.etag}

    @classmethod
    def from_json(cls, data: Dict[str, Any]) -> 'UploadedPart':
        return cls(
            part_number=data.get('partNumber', 0),
            etag=data.get('etag', ''),
        )


# ==================== Recording Session ====================


@dataclass
class RecordingSessionStartResponse:
    """Response from data/recordingSession/start API"""
    session_id: str

    @classmethod
    def from_json(cls, data: Dict[str, Any]) -> 'RecordingSessionStartResponse':
        return cls(session_id=data.get('sessionId', '') or '')

    def to_json(self) -> Dict[str, str]:
        return {'sessionId': self.session_id}


@dataclass
class RecordingSessionUpdateMetadataRequest:
    """Request body for data/recordingSession/updateMetadata.

    `parameters` are sent as top-level JSON keys alongside session_id.
    """
    session_id: str
    parameters: Optional[Dict[str, Any]] = None

    def to_json(self) -> Dict[str, Any]:
        body = dict(self.parameters or {})
        body['session_id'] = self.session_id
        return body


@dataclass
class RecordingSessionUploadFileRequest:
    """One file entry in a data/recordingSession/uploadUrl request"""
    file_name: str
    part_count: int

    def to_json(self) -> Dict[str, Any]:
        return {'fileName': self.file_name, 'partCount': self.part_count}


@dataclass
class RecordingSessionUploadUrlRequest:
    """Request body for data/recordingSession/uploadUrl"""
    session_id: str
    input_name: str
    files: list  # List[RecordingSessionUploadFileRequest]

    def to_json(self) -> Dict[str, Any]:
        return {
            'sessionId': self.session_id,
            'inputName': self.input_name,
            'files': [f.to_json() if hasattr(f, 'to_json') else f for f in self.files],
        }


@dataclass
class RecordingSessionUploadFileResponse:
    """One file in a data/recordingSession/uploadUrl response, with presigned part URLs"""
    file_name: str
    object_key: str
    upload_id: str
    parts: list  # List[PresignedUrlPart]

    @classmethod
    def from_json(cls, data: Dict[str, Any]) -> 'RecordingSessionUploadFileResponse':
        parts_list = data.get('parts', []) or []
        parts = [PresignedUrlPart.from_json(p) for p in parts_list]
        parts.sort(key=lambda p: p.part_number)
        return cls(
            file_name=data.get('fileName', ''),
            object_key=data.get('objectKey', ''),
            upload_id=data.get('uploadId', ''),
            parts=parts,
        )

    def to_json(self) -> Dict[str, Any]:
        return {
            'fileName': self.file_name,
            'objectKey': self.object_key,
            'uploadId': self.upload_id,
            'parts': [p.to_json() if hasattr(p, 'to_json') else p for p in self.parts],
        }


@dataclass
class RecordingSessionUploadUrlResponse:
    """Response from data/recordingSession/uploadUrl"""
    session_id: str
    files: list  # List[RecordingSessionUploadFileResponse]
    expires_in_minutes: int

    @classmethod
    def from_json(cls, data: Dict[str, Any]) -> 'RecordingSessionUploadUrlResponse':
        files_list = data.get('files', []) or []
        return cls(
            session_id=data.get('sessionId', ''),
            files=[RecordingSessionUploadFileResponse.from_json(f) for f in files_list],
            expires_in_minutes=int(data.get('expiresInMinutes') or 0),
        )

    def to_json(self) -> Dict[str, Any]:
        return {
            'sessionId': self.session_id,
            'files': [f.to_json() if hasattr(f, 'to_json') else f for f in self.files],
            'expiresInMinutes': self.expires_in_minutes,
        }


@dataclass
class RecordingSessionCompleteFileRequest:
    """One file in a data/recordingSession/completeUpload request"""
    object_key: str
    upload_id: str
    parts: list  # List[UploadedPart]

    def to_json(self) -> Dict[str, Any]:
        return {
            'objectKey': self.object_key,
            'uploadId': self.upload_id,
            'parts': [p.to_json() if hasattr(p, 'to_json') else p for p in self.parts],
        }


@dataclass
class RecordingSessionCompleteUploadRequest:
    """Request body for data/recordingSession/completeUpload"""
    session_id: str
    name: str
    files: list  # List[RecordingSessionCompleteFileRequest]

    def to_json(self) -> Dict[str, Any]:
        return {
            'sessionId': self.session_id,
            'name': self.name,
            'files': [f.to_json() if hasattr(f, 'to_json') else f for f in self.files],
        }


@dataclass
class RecordingSessionAbortFileRequest:
    """One file in a data/recordingSession/abortUpload request"""
    object_key: str
    upload_id: str

    def to_json(self) -> Dict[str, Any]:
        return {
            'objectKey': self.object_key,
            'uploadId': self.upload_id,
        }


@dataclass
class RecordingSessionAbortUploadRequest:
    """Request body for data/recordingSession/abortUpload"""
    session_id: str
    name: str
    files: list  # List[RecordingSessionAbortFileRequest]

    def to_json(self) -> Dict[str, Any]:
        return {
            'sessionId': self.session_id,
            'name': self.name,
            'files': [f.to_json() if hasattr(f, 'to_json') else f for f in self.files],
        }


@dataclass
class RecordingSessionUploadStatusResponse:
    """Response from data/recordingSession/completeUpload and abortUpload"""
    session_id: str
    status: str

    @classmethod
    def from_json(cls, data: Dict[str, Any]) -> 'RecordingSessionUploadStatusResponse':
        return cls(
            session_id=data.get('sessionId', '') or '',
            status=data.get('status', '') or '',
        )


@dataclass
class ChangePasswordRequest:
    """Change password request data model"""
    old_password: str
    new_password: str
    
    def to_json(self) -> Dict[str, str]:
        return {
            'oldPassword': self.old_password,
            'newPassword': self.new_password,
        }


@dataclass
class ChangePermissionLevelRequest:
    """Change permission level request data model"""
    email: str
    permission_level: int
    
    def to_json(self) -> Dict[str, Any]:
        return {
            'email': self.email,
            'permissionLevel': self.permission_level,
        }


@dataclass
class GoogleSigninRequest:
    """Google sign in request data model"""
    google_id_token: str
    os_type: str
    platform: str

    def to_json(self) -> Dict[str, str]:
        return {
            'application': 'MUDRA_LINK',
            'idToken': self.google_id_token,
            'osType': self.os_type,
            'platform': self.platform,
        }


@dataclass
class AppleSigninRequest:
    """Apple sign in request data model"""
    apple_user_id: str
    first_name: str
    last_name: str
    user_auth_token: str

    def to_json(self) -> Dict[str, str]:
        return {
            'appleUserId': self.apple_user_id,
            'firstName': self.first_name,
            'lastName': self.last_name,
            'userAuthToken': self.user_auth_token,
        }


@dataclass
class UserInfoRequest:
    """User info request data model"""
    
    def to_json(self) -> Dict[str, str]:
        return {
            'application': 'MUDRA_LINK',
        }


@dataclass
class TokenResponse:
    """Token response data model"""
    access_token: str
    refresh_token: str
    
    @classmethod
    def from_json(cls, data: Dict[str, Any]) -> 'TokenResponse':
        return cls(
            access_token=data['accessToken'],
            refresh_token=data['refreshToken']
        )


@dataclass
class RecorderData:
    """Recorder data model"""
    file_name: str
    url: str
    
    @classmethod
    def from_json(cls, data: Dict[str, Any]) -> 'RecorderData':
        return cls(
            file_name=data['fileName'],
            url=data['url']
        )
    
    def to_json(self) -> Dict[str, str]:
        return {
            'fileName': self.file_name,
            'url': self.url,
        }


@dataclass
class RefreshTokenRequest:
    """Refresh token request data model"""
    email: str
    refresh_token: str
    
    def to_json(self) -> Dict[str, str]:
        return {
            'application': 'MUDRA_LINK',
            'email': self.email,
            'refreshToken': self.refresh_token,
        }


@dataclass
class IsEmailAvailableRequest:
    """Is email available request data model"""
    email: str
    
    def to_json(self) -> Dict[str, str]:
        return {
            'email': self.email,
        }


@dataclass
class SignUpRequest:
    """Sign up request data model"""
    email: str
    first_name: str
    last_name: str
    password: str
    
    def to_json(self) -> Dict[str, str]:
        return {
            'email': self.email,
            'firstName': self.first_name,
            'lastName': self.last_name,
            'password': self.password,
        }


@dataclass
class EmailVerificationRequest:
    """Email verification request data model"""
    email: str
    
    def to_json(self) -> Dict[str, str]:
        return {
            'email': self.email,
        }


@dataclass
class GetAcceptTermsRequest:
    """Get accept terms request data model - signInType as parameter"""
    sign_in_type: str = 'google'

    def to_json(self) -> Dict[str, str]:
        return {
            'signInType': self.sign_in_type,
        }


@dataclass
class SetAcceptTermsRequest:
    """Set accept terms request data model - signInType as parameter"""
    sign_in_type: str = 'google'

    def to_json(self) -> Dict[str, str]:
        return {
            'signInType': self.sign_in_type,
        }


@dataclass
class GetResetPasswordEmailRequest:
    """Get reset password email request data model"""
    email: str
    
    def to_json(self) -> Dict[str, str]:
        return {
            'email': self.email,
        }


@dataclass
class ResetPasswordRequest:
    """Reset password request data model"""
    email: str
    password: str
    reset_code: str
    
    def to_json(self) -> Dict[str, str]:
        return {
            'email': self.email,
            'password': self.password,
            'resetCode': self.reset_code,
        }


@dataclass
class FirmwareVersionDetailsRequest:
    """Firmware version details request data model"""
    version: str
    
    def to_json(self) -> Dict[str, str]:
        return {
            'version': self.version,
        }


@dataclass
class LatestFirmwareVersionListRequest:
    """Latest firmware version list request data model"""
    prod_or_dev: str
    limit: int
    
    def to_json(self) -> Dict[str, Any]:
        return {
            'ProdorDev': self.prod_or_dev,
            'limit': self.limit,
        }


@dataclass
class FirmwareVersionData:
    """Firmware version data model"""
    id: int
    version: str
    details: str
    
    @classmethod
    def from_json(cls, data: Dict[str, Any]) -> 'FirmwareVersionData':
        return cls(
            id=data['id'],
            version=data['version'],
            details=data['details']
        )


@dataclass
class FuelGaugeResetRequest:
    """Fuel gauge reset request data model"""
    app_version: str
    firmware_version: str
    reset_date: str
    reset_successful: str
    serial_number: str
    
    def to_json(self) -> Dict[str, str]:
        return {
            'appVersion': self.app_version,
            'firmWareVersion': self.firmware_version,
            'resetDate': self.reset_date,
            'resetSuccessful': self.reset_successful,
            'serialNumber': self.serial_number,
        }


@dataclass
class SetUserCheckPointRequest:
    """Set user checkpoint request data model"""
    check_point: int
    
    def to_json(self) -> Dict[str, Any]:
        return {
            'application': 'MUDRA_LINK',
            'userCheckpoint': self.check_point,
        }


@dataclass
class SetUserDeviceInfoRequest:
    """Set user device info request data model"""
    app_version: str
    firmware_version: str
    
    def to_json(self) -> Dict[str, str]:
        return {
            'application': 'MUDRA_LINK',
            'appVersion': self.app_version,
            'firmwareVersion': self.firmware_version,
        }


@dataclass
class SetSerialNumberRequest:
    """Set serial number request data model"""
    serial_number: str
    
    def to_json(self) -> Dict[str, str]:
        return {
            'userSerialNumber': self.serial_number,
        }


@dataclass
class LicenseSecureTokenRequest:
    """Request for license/secure-token API"""
    securityNumber: int

    def to_json(self) -> Dict[str, Any]:
        return {
            'encryptionMethod': 'ADVANCED',
            'securityNumber': self.securityNumber,
        }


@dataclass
class DeleteAccountRequest:
    """Delete account request data model"""
    email: str
    
    def to_json(self) -> Dict[str, str]:
        return {
            'email': self.email,
        }


@dataclass
class MouseConfiguration:
    """Mouse configuration data model"""
    reversed_tap: bool
    reverse_pinch_and_slide: bool
    twist: bool
    double_twist: bool
    
    @classmethod
    def from_json(cls, data: Dict[str, Any]) -> 'MouseConfiguration':
        return cls(
            reversed_tap=data.get('reversedTap', False),
            reverse_pinch_and_slide=data.get('reversePinchAndSlide', False),
            twist=data.get('twist', False),
            double_twist=data.get('doubleTwist', False),
        )
    
    def to_json(self) -> Dict[str, bool]:
        return {
            'reversedTap': self.reversed_tap,
            'reversePinchAndSlide': self.reverse_pinch_and_slide,
            'twist': self.twist,
            'doubleTwist': self.double_twist,
        }


@dataclass
class KeyboardConfiguration:
    """Keyboard configuration data model"""
    twist: bool
    double_twist: bool
    
    @classmethod
    def from_json(cls, data: Dict[str, Any]) -> 'KeyboardConfiguration':
        return cls(
            twist=data.get('twist', False),
            double_twist=data.get('doubleTwist', False),
        )
    
    def to_json(self) -> Dict[str, bool]:
        return {
            'twist': self.twist,
            'doubleTwist': self.double_twist,
        }


@dataclass
class AdvancedGesturesStatus:
    """Advanced gestures status data model"""
    mouse: MouseConfiguration
    keyboard: KeyboardConfiguration
    
    @classmethod
    def from_json(cls, data: Dict[str, Any]) -> 'AdvancedGesturesStatus':
        return cls(
            mouse=MouseConfiguration.from_json(data.get('mouse', {})),
            keyboard=KeyboardConfiguration.from_json(data.get('keyboard', {})),
        )
    
    @classmethod
    def from_json_string(cls, json_string: str) -> 'AdvancedGesturesStatus':
        data = json.loads(json_string)
        return cls.from_json(data)
    
    def to_json(self) -> Dict[str, Any]:
        return {
            'mouse': self.mouse.to_json(),
            'keyboard': self.keyboard.to_json(),
        }
    
    def to_json_string(self) -> str:
        return json.dumps(self.to_json())
