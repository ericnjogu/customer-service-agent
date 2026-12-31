"""Decode approved Jira files in a short-lived process with no inherited credentials."""

import base64
import io
import json
import resource
import sys


def frames(data):
    """Sample eight frames across a short MP4 using memory-only input and no URL protocols."""
    import av

    with av.open(
        io.BytesIO(data), format="mov", options={"protocol_whitelist": "none", "enable_drefs": "0"}
    ) as clip:
        stream = clip.streams.video[0]
        if (
            stream.codec_context.width * stream.codec_context.height > 5000000
            or not stream.duration
        ):
            raise ValueError("Unsupported dimensions or duration")
        stream.codec_context.thread_count = 1
        images = []
        for i in range(8):
            position = (stream.start_time or 0) + int(stream.duration * i / 8)
            clip.seek(position, stream=stream)
            for frame in clip.decode(stream):
                if frame.pts is not None and frame.pts >= position:
                    images.append((round(float(frame.time), 2), frame.to_image()))
                    break
        return images


def extract(kind, data):
    """Return bounded text or a JPEG contact sheet, dropping image metadata and audio."""
    if kind in {"text/plain", "text/markdown"}:
        return {"text": data.decode("utf8")[:4000]}
    if kind == "application/pdf":
        from pypdf import PdfReader

        doc = PdfReader(io.BytesIO(data))
        return {"text": "\n".join(p.extract_text() for p in doc.pages[:5])[:4000]}
    from PIL import Image

    if kind == "video/mp4":
        images = frames(data)
    else:
        image = Image.open(io.BytesIO(data), formats=["JPEG", "PNG"])
        if image.width * image.height > 12000000:
            raise ValueError("Image too large")
        images = [(0, image)]
    if not images:
        raise ValueError("No frames")
    size = 512 if len(images) > 1 else 1200
    cols = min(4, len(images))
    sheet = Image.new("RGB", (size * cols, size * ((len(images) + cols - 1) // cols)), "white")
    for i, (_, image) in enumerate(images):
        image.thumbnail((size, size))
        sheet.paste(image, (i % cols * size, i // cols * size))
    output = io.BytesIO()
    sheet.save(output, format="JPEG", quality=80)
    return {
        "image": base64.b64encode(output.getvalue()).decode(),
        "seconds": [t for t, _ in images],
    }


if __name__ == "__main__":
    resource.setrlimit(resource.RLIMIT_CPU, (12, 12))
    if sys.platform == "linux":
        resource.setrlimit(resource.RLIMIT_AS, (800 * 1024**2,) * 2)
    print(json.dumps(extract(sys.argv[1], sys.stdin.buffer.read())))
