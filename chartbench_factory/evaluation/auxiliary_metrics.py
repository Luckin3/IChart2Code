from __future__ import annotations

import math
import os
import re
from pathlib import Path
from typing import Any, Callable

import numpy as np
from PIL import Image
from PIL import ImageOps


OcrReader = Callable[[Path], str]
ClipSimilarityFn = Callable[[Path, Path], float]


class AuxiliaryAutomaticMetricsEvaluator:
    """Compute conventional screenshot/text similarity metrics when available."""

    def __init__(
        self,
        *,
        ocr_reader: OcrReader | None = None,
        clip_similarity_fn: ClipSimilarityFn | None = None,
        clip_backend: "ClipBackend | None" = None,
    ) -> None:
        self.ocr_reader = ocr_reader or OcrBackend()
        self.clip_similarity_fn = clip_similarity_fn or clip_backend or ClipBackend.from_environment()

    def evaluate(
        self,
        *,
        reference_screenshot_path: str | Path,
        candidate_screenshot_path: str | Path,
    ) -> dict[str, Any]:
        reference = Path(reference_screenshot_path)
        candidate = Path(candidate_screenshot_path)
        return {
            "ssim": _metric_result(lambda: compute_ssim(reference, candidate)),
            "ms_ssim": _metric_result(lambda: compute_ms_ssim(reference, candidate)),
            "chart_region_ssim": _metric_result(lambda: compute_chart_region_ssim(reference, candidate)),
            "clip_similarity": _metric_result(lambda: compute_clip_similarity(reference, candidate, self.clip_similarity_fn)),
            **compute_ocr_metric_results(reference, candidate, self.ocr_reader),
            "lpips": _metric_result(lambda: compute_lpips(reference, candidate)),
        }


def compute_ssim(reference_screenshot_path: str | Path, candidate_screenshot_path: str | Path) -> float:
    from skimage.metrics import structural_similarity

    reference = _load_grayscale(reference_screenshot_path)
    candidate = _load_grayscale(candidate_screenshot_path, size=(reference.shape[1], reference.shape[0]))
    score = structural_similarity(reference, candidate, data_range=255)
    return _clean_score(score)


def compute_ms_ssim(reference_screenshot_path: str | Path, candidate_screenshot_path: str | Path) -> float:
    from skimage.metrics import structural_similarity

    reference = _load_grayscale(reference_screenshot_path)
    candidate = _load_grayscale(candidate_screenshot_path, size=(reference.shape[1], reference.shape[0]))
    weights = (0.0448, 0.2856, 0.3001, 0.2363, 0.1333)
    scores: list[float] = []
    for _weight in weights:
        min_side = min(reference.shape[:2])
        if min_side < 32:
            break
        score = structural_similarity(reference, candidate, data_range=255)
        scores.append(max(1e-6, _clean_score(score)))
        reference = _downsample_grayscale(reference)
        candidate = _downsample_grayscale(candidate)
    if not scores:
        return compute_ssim(reference_screenshot_path, candidate_screenshot_path)
    used_weights = weights[: len(scores)]
    weight_sum = sum(used_weights)
    normalized_weights = [weight / weight_sum for weight in used_weights]
    ms_score = math.prod(score**weight for score, weight in zip(scores, normalized_weights))
    return _clean_score(ms_score)


def compute_chart_region_ssim(reference_screenshot_path: str | Path, candidate_screenshot_path: str | Path) -> float:
    from skimage.metrics import structural_similarity

    reference_rgb = _load_rgb(reference_screenshot_path)
    candidate_rgb = _load_rgb(candidate_screenshot_path, size=(reference_rgb.shape[1], reference_rgb.shape[0]))
    bbox = _estimate_chart_region_bbox(reference_rgb, candidate_rgb)
    ref_region = _rgb_to_grayscale(reference_rgb[bbox[1] : bbox[3], bbox[0] : bbox[2]])
    cand_region = _rgb_to_grayscale(candidate_rgb[bbox[1] : bbox[3], bbox[0] : bbox[2]])
    if min(ref_region.shape[:2]) < 7:
        return compute_ssim(reference_screenshot_path, candidate_screenshot_path)
    score = structural_similarity(ref_region, cand_region, data_range=255)
    return _clean_score(score)


def compute_clip_similarity(
    reference_screenshot_path: str | Path,
    candidate_screenshot_path: str | Path,
    clip_similarity_fn: ClipSimilarityFn | None = None,
) -> float:
    if clip_similarity_fn is not None:
        return _clean_score(clip_similarity_fn(Path(reference_screenshot_path), Path(candidate_screenshot_path)))
    return _clean_score(ClipBackend.from_environment()(Path(reference_screenshot_path), Path(candidate_screenshot_path)))


def compute_ocr_text_bleu(
    reference_screenshot_path: str | Path,
    candidate_screenshot_path: str | Path,
    ocr_reader: OcrReader | None = None,
) -> dict[str, Any]:
    return compute_ocr_text_similarity_metrics(reference_screenshot_path, candidate_screenshot_path, ocr_reader)[
        "ocr_text_bleu"
    ]


def compute_ocr_metric_results(
    reference_screenshot_path: str | Path,
    candidate_screenshot_path: str | Path,
    ocr_reader: OcrReader | None = None,
) -> dict[str, dict[str, Any]]:
    try:
        metrics = compute_ocr_text_similarity_metrics(reference_screenshot_path, candidate_screenshot_path, ocr_reader)
    except Exception as exc:
        reason = str(exc)
        return {
            "ocr_text_bleu": {"value": None, "status": "unavailable", "reason": reason},
            "ocr_rouge_l": {"value": None, "status": "unavailable", "reason": reason},
            "ocr_normalized_edit_similarity": {"value": None, "status": "unavailable", "reason": reason},
            "ocr_token_f1": {"value": None, "status": "unavailable", "reason": reason},
        }
    return {key: {"status": "ok", **value} for key, value in metrics.items()}


def compute_ocr_text_similarity_metrics(
    reference_screenshot_path: str | Path,
    candidate_screenshot_path: str | Path,
    ocr_reader: OcrReader | None = None,
) -> dict[str, dict[str, Any]]:
    if ocr_reader is None:
        ocr_reader = _default_ocr_reader
    reference_text = ocr_reader(Path(reference_screenshot_path))
    candidate_text = ocr_reader(Path(candidate_screenshot_path))
    common = {
        "reference_text": reference_text,
        "candidate_text": candidate_text,
    }
    return {
        "ocr_text_bleu": {"value": _sentence_bleu(reference_text, candidate_text), **common},
        "ocr_rouge_l": {"value": _rouge_l(reference_text, candidate_text), **common},
        "ocr_normalized_edit_similarity": {"value": _normalized_edit_similarity(reference_text, candidate_text), **common},
        "ocr_token_f1": {"value": _token_f1(reference_text, candidate_text), **common},
    }


def compute_lpips(reference_screenshot_path: str | Path, candidate_screenshot_path: str | Path) -> float:
    try:
        import lpips
        import torch
    except ImportError as exc:
        raise RuntimeError("LPIPS is unavailable: install the lpips package and its model weights.") from exc

    device = "cuda" if torch.cuda.is_available() else "cpu"
    loss_fn = lpips.LPIPS(net="alex").to(device)
    reference = _load_lpips_tensor(reference_screenshot_path, device=device)
    candidate = _load_lpips_tensor(candidate_screenshot_path, device=device, size=(reference.shape[-1], reference.shape[-2]))
    with torch.no_grad():
        distance = float(loss_fn(reference, candidate).item())
    if math.isnan(distance) or math.isinf(distance):
        raise ValueError(f"Invalid LPIPS distance: {distance}")
    return max(0.0, distance)


def _metric_result(compute: Callable[[], Any]) -> dict[str, Any]:
    try:
        value = compute()
    except Exception as exc:  # Optional dependencies should not block core evaluation.
        return {"value": None, "status": "unavailable", "reason": str(exc)}
    if isinstance(value, dict):
        return {"status": "ok", **value}
    return {"value": value, "status": "ok"}


def _load_grayscale(path: str | Path, *, size: tuple[int, int] | None = None) -> np.ndarray:
    image = Image.open(path).convert("L")
    if size is not None and image.size != size:
        image = image.resize(size)
    return np.asarray(image, dtype=np.uint8)


def _load_rgb(path: str | Path, *, size: tuple[int, int] | None = None) -> np.ndarray:
    image = Image.open(path).convert("RGB")
    if size is not None and image.size != size:
        image = image.resize(size)
    return np.asarray(image, dtype=np.uint8)


def _rgb_to_grayscale(image: np.ndarray) -> np.ndarray:
    return np.asarray(Image.fromarray(image).convert("L"), dtype=np.uint8)


def _downsample_grayscale(image: np.ndarray) -> np.ndarray:
    pil_image = Image.fromarray(image)
    width = max(1, pil_image.width // 2)
    height = max(1, pil_image.height // 2)
    return np.asarray(pil_image.resize((width, height), resample=Image.Resampling.BOX), dtype=np.uint8)


def _estimate_chart_region_bbox(reference_rgb: np.ndarray, candidate_rgb: np.ndarray) -> tuple[int, int, int, int]:
    combined = np.concatenate([reference_rgb.reshape(-1, 3), candidate_rgb.reshape(-1, 3)], axis=0)
    background = np.median(combined, axis=0)
    ref_distance = np.linalg.norm(reference_rgb.astype(np.float32) - background, axis=2)
    cand_distance = np.linalg.norm(candidate_rgb.astype(np.float32) - background, axis=2)
    mask = (ref_distance > 12.0) | (cand_distance > 12.0)
    ys, xs = np.where(mask)
    height, width = reference_rgb.shape[:2]
    if len(xs) == 0 or len(ys) == 0:
        return (0, 0, width, height)
    padding = 12
    left = max(0, int(xs.min()) - padding)
    right = min(width, int(xs.max()) + padding + 1)
    top = max(0, int(ys.min()) - padding)
    bottom = min(height, int(ys.max()) + padding + 1)
    if right - left < 32 or bottom - top < 32:
        return (0, 0, width, height)
    return (left, top, right, bottom)


def _sentence_bleu(reference_text: str, candidate_text: str) -> float:
    from nltk.translate.bleu_score import SmoothingFunction
    from nltk.translate.bleu_score import sentence_bleu

    reference_tokens = _tokenize_text(reference_text)
    candidate_tokens = _tokenize_text(candidate_text)
    if not reference_tokens and not candidate_tokens:
        return 1.0
    if not reference_tokens or not candidate_tokens:
        return 0.0
    weights = _bleu_weights(min(4, len(reference_tokens), len(candidate_tokens)))
    score = sentence_bleu(
        [reference_tokens],
        candidate_tokens,
        weights=weights,
        smoothing_function=SmoothingFunction().method1,
    )
    return _clean_score(score)


def _bleu_weights(n: int) -> tuple[float, ...]:
    n = max(1, n)
    return tuple(1.0 / n for _ in range(n))


def _tokenize_text(text: str) -> list[str]:
    return re.findall(r"\w+", text.lower())


def _rouge_l(reference_text: str, candidate_text: str) -> float:
    reference_tokens = _tokenize_text(reference_text)
    candidate_tokens = _tokenize_text(candidate_text)
    if not reference_tokens and not candidate_tokens:
        return 1.0
    if not reference_tokens or not candidate_tokens:
        return 0.0
    lcs = _lcs_length(reference_tokens, candidate_tokens)
    precision = lcs / len(candidate_tokens)
    recall = lcs / len(reference_tokens)
    if precision + recall == 0:
        return 0.0
    return _clean_score((2 * precision * recall) / (precision + recall))


def _normalized_edit_similarity(reference_text: str, candidate_text: str) -> float:
    reference = " ".join(_tokenize_text(reference_text))
    candidate = " ".join(_tokenize_text(candidate_text))
    if not reference and not candidate:
        return 1.0
    denominator = max(len(reference), len(candidate))
    if denominator == 0:
        return 0.0
    return _clean_score(1.0 - (_levenshtein_distance(reference, candidate) / denominator))


def _token_f1(reference_text: str, candidate_text: str) -> float:
    from collections import Counter

    reference_tokens = _tokenize_text(reference_text)
    candidate_tokens = _tokenize_text(candidate_text)
    if not reference_tokens and not candidate_tokens:
        return 1.0
    if not reference_tokens or not candidate_tokens:
        return 0.0
    reference_counts = Counter(reference_tokens)
    candidate_counts = Counter(candidate_tokens)
    overlap = sum((reference_counts & candidate_counts).values())
    if overlap == 0:
        return 0.0
    precision = overlap / len(candidate_tokens)
    recall = overlap / len(reference_tokens)
    return _clean_score((2 * precision * recall) / (precision + recall))


def _lcs_length(reference_tokens: list[str], candidate_tokens: list[str]) -> int:
    previous = [0] * (len(candidate_tokens) + 1)
    for reference_token in reference_tokens:
        current = [0]
        for index, candidate_token in enumerate(candidate_tokens, 1):
            if reference_token == candidate_token:
                current.append(previous[index - 1] + 1)
            else:
                current.append(max(previous[index], current[-1]))
        previous = current
    return previous[-1]


def _levenshtein_distance(reference: str, candidate: str) -> int:
    if len(reference) < len(candidate):
        reference, candidate = candidate, reference
    previous = list(range(len(candidate) + 1))
    for i, reference_char in enumerate(reference, 1):
        current = [i]
        for j, candidate_char in enumerate(candidate, 1):
            insert_cost = current[j - 1] + 1
            delete_cost = previous[j] + 1
            replace_cost = previous[j - 1] + (reference_char != candidate_char)
            current.append(min(insert_cost, delete_cost, replace_cost))
        previous = current
    return previous[-1]


def _load_lpips_tensor(path: str | Path, *, device: str, size: tuple[int, int] | None = None):
    import torch

    image = Image.open(path).convert("RGB")
    if size is not None and image.size != size:
        image = image.resize(size)
    array = np.asarray(image, dtype=np.float32) / 127.5 - 1.0
    tensor = torch.from_numpy(array).permute(2, 0, 1).unsqueeze(0)
    return tensor.to(device)


def _default_ocr_reader(path: Path) -> str:
    return OcrBackend()(path)


class ClipBackend:
    def __init__(
        self,
        *,
        model: Any | None = None,
        processor: Any | None = None,
        model_name_or_path: str = "openai/clip-vit-base-patch32",
        device: str | None = None,
        local_files_only: bool = False,
    ) -> None:
        self.model_name_or_path = model_name_or_path
        self.device = device
        self.local_files_only = local_files_only
        self._model = model
        self._processor = processor

    @classmethod
    def from_environment(cls) -> "ClipBackend":
        model_name = os.environ.get("CHARTBENCH_CLIP_MODEL", "openai/clip-vit-base-patch32")
        local_files_only = os.environ.get("CHARTBENCH_CLIP_LOCAL_ONLY", "").lower() in {"1", "true", "yes"}
        device = os.environ.get("CHARTBENCH_CLIP_DEVICE") or None
        return cls(model_name_or_path=model_name, device=device, local_files_only=local_files_only)

    def __call__(self, reference_screenshot_path: Path, candidate_screenshot_path: Path) -> float:
        import torch
        import torch.nn.functional as functional

        model = self._load_model()
        processor = self._load_processor()
        device = self.device or ("cuda" if torch.cuda.is_available() else "cpu")
        model = model.to(device)
        model.eval()
        images = [
            Image.open(reference_screenshot_path).convert("RGB"),
            Image.open(candidate_screenshot_path).convert("RGB"),
        ]
        inputs = processor(images=images, return_tensors="pt")
        inputs = {key: value.to(device) if hasattr(value, "to") else value for key, value in inputs.items()}
        with torch.no_grad():
            features = model.get_image_features(**inputs)
        features = functional.normalize(features, dim=-1)
        score = (features[0] * features[1]).sum().item()
        return _clean_score((score + 1.0) / 2.0)

    def _load_model(self) -> Any:
        if self._model is None:
            from transformers import CLIPModel

            self._model = CLIPModel.from_pretrained(self.model_name_or_path, local_files_only=self.local_files_only)
        return self._model

    def _load_processor(self) -> Any:
        if self._processor is None:
            from transformers import CLIPProcessor

            self._processor = CLIPProcessor.from_pretrained(self.model_name_or_path, local_files_only=self.local_files_only)
        return self._processor


class OcrBackend:
    def __init__(self, *, languages: list[str] | None = None, prefer_easyocr: bool = False) -> None:
        self.languages = languages or ["en"]
        self.prefer_easyocr = prefer_easyocr
        self._easyocr_reader = None

    def __call__(self, path: Path) -> str:
        if self.prefer_easyocr:
            return self._read_easyocr(path)
        try:
            return self._read_pytesseract(path)
        except Exception as pytesseract_error:
            try:
                return self._read_easyocr(path)
            except Exception as easyocr_error:
                raise RuntimeError(
                    "OCR-text BLEU is unavailable: install pytesseract with the Tesseract binary "
                    "or install easyocr."
                ) from easyocr_error

    def _read_pytesseract(self, path: Path) -> str:
        import pytesseract

        image = Image.open(path).convert("RGB")
        image = ImageOps.autocontrast(image)
        return str(pytesseract.image_to_string(image) or "").strip()

    def _read_easyocr(self, path: Path) -> str:
        import easyocr

        if self._easyocr_reader is None:
            self._easyocr_reader = easyocr.Reader(self.languages, gpu=False)
        pieces = self._easyocr_reader.readtext(str(path), detail=0)
        return " ".join(str(piece) for piece in pieces).strip()


def _legacy_pytesseract_reader(path: Path) -> str:
    try:
        import pytesseract
    except ImportError as exc:
        raise RuntimeError("OCR-text BLEU is unavailable: pytesseract is not installed.") from exc
    return str(pytesseract.image_to_string(Image.open(path)) or "").strip()


def _clean_score(value: Any) -> float:
    score = float(value)
    if math.isnan(score) or math.isinf(score):
        raise ValueError(f"Invalid metric score: {score}")
    return max(0.0, min(1.0, score))
