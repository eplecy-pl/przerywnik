"""Browser handoffs only; publishing remains the user's decision."""
from urllib.parse import urlencode
from pathlib import Path
from PIL import Image, ImageDraw, ImageFont


def platform_icon(platform: str) -> Image.Image:
    """Small local platform cues; labels remain the accessible names."""
    colors = {"Facebook": "#1877f2", "Instagram": "#b53491", "X": "#111111", "LinkedIn": "#0a66c2"}
    image = Image.new("RGBA", (64, 64), (0, 0, 0, 0))
    draw = ImageDraw.Draw(image)
    draw.rounded_rectangle((2, 2, 62, 62), radius=13, fill=colors[platform])
    if platform == "Instagram":
        draw.rounded_rectangle((14, 14, 50, 50), radius=10, outline="white", width=4)
        draw.ellipse((23, 23, 41, 41), outline="white", width=4)
        draw.ellipse((43, 17, 48, 22), fill="white")
    elif platform == "X":
        draw.line((17, 14, 47, 50), fill="white", width=5)
        draw.line((46, 14, 17, 50), fill="white", width=4)
    else:
        path = Path("C:/Windows/Fonts/arialbd.ttf")
        font = ImageFont.truetype(str(path), 47 if platform == "Facebook" else 31) if path.exists() else ImageFont.load_default()
        draw.text((32, 33), "f" if platform == "Facebook" else "in", font=font, fill="white", anchor="mm")
    return image


def share_url(platform: str, text: str) -> str:
    if platform == "X":
        return "https://x.com/intent/tweet?" + urlencode({"text": text})
    return {
        "Facebook": "https://www.facebook.com/",
        "Instagram": "https://www.instagram.com/",
        "LinkedIn": "https://www.linkedin.com/feed/",
    }[platform]
