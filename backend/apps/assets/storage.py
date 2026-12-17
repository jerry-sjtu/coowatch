import boto3
from botocore.config import Config
from django.conf import settings


def client():
    return boto3.client(
        "s3",
        endpoint_url=settings.S3_ENDPOINT,
        region_name=settings.S3_REGION,
        config=Config(
            signature_version="s3v4",
            connect_timeout=5,
            read_timeout=20,
            retries={"max_attempts": 2},
            request_checksum_calculation="when_required",
        ),
    )


def upload_url(asset):
    if not settings.S3_BUCKET:
        return f"/api/v1/assets/{asset.public_id}/bytes"
    return client().generate_presigned_url(
        "put_object",
        Params={
            "Bucket": settings.S3_BUCKET,
            "Key": asset.staging_key,
            "ContentLength": asset.size,
            "ContentType": "application/octet-stream",
        },
        ExpiresIn=300,
    )


def put(key, data):
    if settings.S3_BUCKET:
        client().put_object(
            Bucket=settings.S3_BUCKET, Key=key, Body=data, IfNoneMatch="*"
        )
    else:
        path = settings.PRIVATE_ROOT / key
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("xb") as output:
            output.write(data)


def read(key, limit):
    if settings.S3_BUCKET:
        response = client().get_object(Bucket=settings.S3_BUCKET, Key=key)
        with response["Body"] as stream:
            return stream.read(limit + 1)
    with (settings.PRIVATE_ROOT / key).open("rb") as stream:
        return stream.read(limit + 1)


def remove(key):
    if settings.S3_BUCKET:
        client().delete_object(Bucket=settings.S3_BUCKET, Key=key)
    else:
        (settings.PRIVATE_ROOT / key).unlink(missing_ok=True)
