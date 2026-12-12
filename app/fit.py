"""Decides whether an image looks good on a 3840x2160 screen, and how."""
from dataclasses import dataclass

CANVAS_W, CANVAS_H = 3840, 2160
RATIO = CANVAS_W / CANVAS_H
MAT_BOX_W, MAT_BOX_H = 3440, 1800  # largest area the art occupies on a mat
MAX_UPSCALE = 1.3
FULL_MAX_LOSS = 0.08  # crop this small is applied without asking
FILL_MAX_LOSS = 0.45  # beyond this, cropping is not offered
MIN_RATIO, MAX_RATIO = 0.4, 3.2  # scrolls and slivers are hidden


@dataclass(frozen=True)
class Fit:
    kind: str  # "full" or "mat": the default layout
    can_fill: bool  # whether cropping to fill the screen is offered
    crop_loss: float  # fraction of the work lost when filling


def crop_loss(w: int, h: int) -> float:
    r = w / h
    return 1 - min(r / RATIO, RATIO / r)


def assess(w: int, h: int) -> Fit | None:
    """w and h are the pixels we can actually download. None means hide the work."""
    if w <= 0 or h <= 0 or not MIN_RATIO <= w / h <= MAX_RATIO:
        return None
    loss = crop_loss(w, h)
    cropped_w = min(w, h * RATIO)
    can_fill = loss <= FILL_MAX_LOSS and CANVAS_W / cropped_w <= MAX_UPSCALE
    if can_fill and loss <= FULL_MAX_LOSS:
        return Fit("full", True, loss)
    if min(MAT_BOX_W / w, MAT_BOX_H / h) <= MAX_UPSCALE:
        return Fit("mat", can_fill, loss)
    return None


# Uploads are chosen by a person, so softness is warned about rather than hidden.
UPLOAD_MAX_UPSCALE = 3.0  # past this even a mat looks blurry; refused


def advise(w: int, h: int) -> dict:
    """The verdict shown before an upload is added. fit is None when it is refused."""
    if w <= 0 or h <= 0 or not MIN_RATIO <= w / h <= MAX_RATIO:
        return {"fit": None, "level": "no", "message": "This shape is too long and thin for the screen."}
    loss = crop_loss(w, h)
    fill_scale = CANVAS_W / min(w, h * RATIO)
    mat_scale = min(MAT_BOX_W / w, MAT_BOX_H / h)
    can_fill = loss <= FILL_MAX_LOSS and fill_scale <= UPLOAD_MAX_UPSCALE
    if can_fill and loss <= FULL_MAX_LOSS:
        kind, scale = "full", fill_scale
    elif mat_scale <= UPLOAD_MAX_UPSCALE:
        kind, scale = "mat", mat_scale
    else:
        return {"fit": None, "level": "no",
                "message": f"Too small: {w} × {h} would be enlarged {mat_scale:.1f}× and look blurry. "
                           "Look for a larger version."}
    pct = round(loss * 100)
    if kind == "full":
        message = "Fills the screen." if pct < 1 else f"Fills the screen, losing {pct}% at the edges."
    elif can_fill:
        message = f"Shown on a mat. It can fill the screen if you crop {pct}%."
    else:
        message = "Shown on a mat. The shape is too far from 16:9 to fill the screen."
    soft = scale > MAX_UPSCALE
    if soft:
        message += f" It will look soft: enlarged {scale:.1f}× (best is under {MAX_UPSCALE}×)."
    level = "soft" if soft else "good" if kind == "full" else "mat"
    return {"fit": Fit(kind, can_fill, loss), "level": level, "message": message, "upscale": round(scale, 2)}
