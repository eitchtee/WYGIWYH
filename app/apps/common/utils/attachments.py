from django.http import FileResponse

# Types browsers render without running script; anything else (HTML, SVG...) is downloaded
INLINE_SAFE_CONTENT_TYPES = {
    "application/pdf",
    "image/gif",
    "image/jpeg",
    "image/png",
    "image/webp",
}


def attachment_response(file, filename, content_type):
    """Serves a user-uploaded file, inline only when its type can't run script on our origin."""
    return FileResponse(
        file.open("rb"),
        as_attachment=content_type not in INLINE_SAFE_CONTENT_TYPES,
        filename=filename,
        content_type=content_type or "application/octet-stream",
    )
