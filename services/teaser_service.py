import base64
import io
from pathlib import Path

from PIL import Image, ImageDraw, ImageFilter


def encode_mask(mask: Image.Image | None) -> str:
    if mask is None:
        return ""

    buffer = io.BytesIO()
    mask.convert("L").save(buffer, format="PNG")
    return base64.b64encode(buffer.getvalue()).decode("ascii")


def decode_mask(mask_data: str | None, size: tuple[int, int]) -> Image.Image:
    if not mask_data:
        return Image.new("L", size, 0)

    try:
        raw = base64.b64decode(mask_data)
        with Image.open(io.BytesIO(raw)) as mask:
            return mask.convert("L").resize(size, Image.NEAREST)
    except Exception:
        return Image.new("L", size, 0)


def render_teaser_image(
    input_path: str,
    style: str = "original",
    blur_strength: int = 40,
    blur_mask: Image.Image | str | None = None,
    blur_objects: list[dict] | None = None,
    show_mask: bool = False,
) -> Image.Image:
    source = Path(input_path)
    if not source.exists():
        raise FileNotFoundError(f"Input image not found: {input_path}")

    normalized_style = (style or "original").strip().lower()
    strength = max(1, min(80, int(blur_strength or 40)))

    with Image.open(source) as img:
        original = img.convert("RGB")

    if normalized_style == "original":
        return original

    if normalized_style == "blur":
        return original.filter(ImageFilter.GaussianBlur(radius=strength))

    if normalized_style not in {"paint_blur", "object_blur"}:
        raise ValueError(f"Unsupported teaser style: {style}")

    if blur_objects:
        mask = Image.new("L", original.size, 0)
        draw = ImageDraw.Draw(mask)
        for obj in blur_objects:
            obj_type = obj.get("type")
            if obj_type == "brush":
                for point in obj.get("points", []):
                    try:
                        x, y, radius = point
                    except ValueError:
                        continue
                    draw.ellipse((x - radius, y - radius, x + radius, y + radius), fill=255)
            elif obj_type == "ellipse":
                bbox = obj.get("bbox") or []
                if len(bbox) == 4:
                    x1, y1, x2, y2 = bbox
                    draw.ellipse((x1, y1, x2, y2), fill=255)
    elif isinstance(blur_mask, Image.Image):
        mask = blur_mask.convert("L").resize(original.size, Image.NEAREST)
    else:
        mask = decode_mask(blur_mask, original.size)

    blurred = original.filter(ImageFilter.GaussianBlur(radius=strength))
    rendered = Image.composite(blurred, original, mask)

    if show_mask:
        overlay = Image.new("RGB", original.size, (255, 0, 0))
        visible_mask = mask.point(lambda value: 110 if value else 0)
        rendered = Image.composite(overlay, rendered, visible_mask)

    return rendered


def generate_teaser(
    input_path: str,
    style: str = "original",
    blur_strength: int = 40,
    output_dir: str | None = None,
    blur_mask: Image.Image | str | None = None,
    blur_objects: list[dict] | None = None,
) -> str:
    source = Path(input_path)

    if not source.exists():
        raise FileNotFoundError(f"Input image not found: {input_path}")

    normalized_style = (style or "original").strip().lower()
    if normalized_style == "original":
        return str(source)

    if normalized_style not in {"blur", "paint_blur", "object_blur"}:
        raise ValueError(f"Unsupported teaser style: {style}")

    strength = max(1, min(80, int(blur_strength or 40)))
    target_dir = Path(output_dir) if output_dir else Path("generated_teasers")
    target_dir.mkdir(parents=True, exist_ok=True)

    suffix = source.suffix.lower()
    if suffix not in {".jpg", ".jpeg", ".png", ".webp"}:
        suffix = ".jpg"

    mask_suffix = ""
    if normalized_style in {"paint_blur", "object_blur"}:
        mask_suffix = "_mask"

    output_path = target_dir / f"{source.stem}_{normalized_style}_{strength}{mask_suffix}{suffix}"
    teaser = render_teaser_image(
        str(source),
        style=normalized_style,
        blur_strength=strength,
        blur_mask=blur_mask,
        blur_objects=blur_objects,
    )

    if suffix in {".jpg", ".jpeg"}:
        teaser = teaser.convert("RGB")
        teaser.save(output_path, "JPEG", quality=95, optimize=True)
    else:
        teaser.save(output_path)

    return str(output_path)
