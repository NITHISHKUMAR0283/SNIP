import io
import os
from minio import Minio

_client: Minio | None = None
_presign_client: Minio | None = None
REPORT_BUCKET_NAME = "images"


def get_report_storage() -> tuple[Minio, str]:
    global _client
    if _client is None:
        endpoint = os.environ.get("MINIO_ENDPOINT", "127.0.0.1:9000")
        access_key = os.environ.get("MINIO_ROOT_USER")
        secret_key = os.environ.get("MINIO_ROOT_PASSWORD")
        if not access_key or not secret_key:
            raise RuntimeError("MinIO credentials are not configured")
        _client = Minio(endpoint, access_key=access_key, secret_key=secret_key, secure=False)
    return _client, REPORT_BUCKET_NAME


def get_report_presign_client() -> Minio:
    global _presign_client
    if _presign_client is None:
        endpoint = os.environ.get("MINIO_PUBLIC_ENDPOINT") or os.environ.get(
            "MINIO_ENDPOINT", "127.0.0.1:9000"
        )
        access_key = os.environ.get("MINIO_ROOT_USER")
        secret_key = os.environ.get("MINIO_ROOT_PASSWORD")
        if not access_key or not secret_key:
            raise RuntimeError("MinIO credentials are not configured")
        _presign_client = Minio(
            endpoint, access_key=access_key, secret_key=secret_key, secure=False
        )
    return _presign_client


def upload_report_csv(object_name: str, content: str) -> None:
    client, bucket_name = get_report_storage()
    payload = content.encode("utf-8")
    client.put_object(
        bucket_name,
        object_name,
        io.BytesIO(payload),
        length=len(payload),
        content_type="text/csv; charset=utf-8",
    )
