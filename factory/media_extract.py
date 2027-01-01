"""Decode selected Jira files in a short-lived process with no inherited credentials."""

import base64
import io
import json
import resource
import sys


def frames(data):
    """Sample eight frames across an MP4 using memory-only input and no URL protocols."""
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
                    image = frame.to_image()
                    image.thumbnail((512, 512))
                    images.append((round(float(frame.time), 2), image))
                    break
        return images


def extract(kind, data):
    """Return bounded text or a JPEG contact sheet, dropping image metadata and audio."""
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
    if sys.argv[1] == "application/pdf":
        from pypdf import PdfReader

        resource.setrlimit(resource.RLIMIT_FSIZE, (int(sys.argv[2]),) * 2)

        for number, page in enumerate(PdfReader(sys.stdin.buffer).pages, 1):
            content = page.extract_text()
            if content.strip():
                print(f"Page {number}\n{content}")
    else:
        print(json.dumps(extract(sys.argv[1], sys.stdin.buffer.read())))
