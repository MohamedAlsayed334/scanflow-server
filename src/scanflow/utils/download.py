import os
import sys
import hashlib
import logging
from enum import Enum
from dataclasses import dataclass
from typing import Callable, Iterable, Optional, Dict, List, Union
from .download_file import download_url_to_file
from .paths import get_models_dir

logger = logging.getLogger(__name__)

# Paths / Globals: model storage follows the server's MODEL_DIR setting.


_download_event_callback: Optional[Callable[..., None]] = None


def set_download_callback(callback: Callable[..., None]):
    """Register a global callback to be notified of model download events.

    Args:
        callback: Callable(status: str, name: str, **kwargs)
    """
    global _download_event_callback
    _download_event_callback = callback


def notify_download_event(status: str, name: str, **kwargs):
    """Notify subscribers about a download event without hard dependency on UI.

    Extra keyword arguments may include: model_id, file_url, file_path,
    downloaded, total, error_msg.
    """
    try:
        if _download_event_callback:
            _download_event_callback(status, name, **kwargs)
    except Exception:
        # Never allow UI notification failures to break downloads
        pass


def calculate_sha256_checksum(file_path: str) -> str:
    sha256_hash = hashlib.sha256()
    with open(file_path, "rb") as f:
        for byte_block in iter(lambda: f.read(4096), b""):
            sha256_hash.update(byte_block)
    return sha256_hash.hexdigest()


def calculate_md5_checksum(file_path: str) -> str:
    md5_hash = hashlib.md5()
    with open(file_path, "rb") as f:
        for byte_block in iter(lambda: f.read(4096), b""):
            md5_hash.update(byte_block)
    return md5_hash.hexdigest()


class ModelID(Enum):
    MANGA_OCR_MOBILE_ONNX = "manga-ocr-mobile-onnx"
    MANGA_OCR_INT8_ONNX = "manga-ocr-int8-onnx"
    AOT_ONNX = "aot-onnx"
    LAMA_ONNX = "lama-manga-dynamic"
    RTDETR_INT8_ONNX = "rtdetr-int8-onnx"

    # PPOCRv5 Detection Models
    PPOCR_V5_DET_MOBILE = "ppocr-v5-det-mobile"
    PPOCR_V5_DET_SERVER = "ppocr-v5-det-server"

    # PPOCRv5 Recognition Models - Chinese
    PPOCR_V5_REC_MOBILE = "ppocr-v5-rec-ch-mobile"
    PPOCR_V5_REC_SERVER = "ppocr-v5-rec-ch-server"
    PPOCR_V6_REC_SMALL = "ppocr-v6-rec-ch-small"

    # PPOCRv5 Recognition Models - Other Languages
    PPOCR_V5_REC_EN_MOBILE = "ppocr-v5-rec-en-mobile"
    PPOCR_V5_REC_KOREAN_MOBILE = "ppocr-v5-rec-korean-mobile"
    PPOCR_V5_REC_LATIN_MOBILE = "ppocr-v5-rec-latin-mobile"
    PPOCR_V5_REC_ESLAV_MOBILE = "ppocr-v5-rec-eslav-mobile"

    # PPOCRv4 Classifier

    # Script (OSD) Detection
    OSD_SCRIPT_DETECTOR_ONNX = "osd-script-detector-onnx"


@dataclass(frozen=True)
class ModelSpec:
    id: ModelID
    url: str
    files: List[str]
    sha256: List[Optional[str]]
    save_dir: str
    additional_urls: Optional[Dict[str, str]] = None  # dict remote filename -> url
    # Optional mapping of remote filename -> local filename to save as
    save_as: Optional[Dict[str, str]] = None

    def as_legacy_dict(self) -> Dict[str, Union[str, List[str]]]:
        """Return a dict shaped like the old module-level *_data objects."""
        return {
            "url": self.url,
            "files": list(self.files),
            "sha256_pre_calculated": list(self.sha256),
            "save_dir": _resolve_save_dir(self),
        }


def _resolve_save_dir(spec: ModelSpec) -> str:
    """Resolve a spec's save directory against the current ``MODEL_DIR``.

    Default specs store relative subpaths so changing ``MODEL_DIR`` after this
    module is imported still takes effect. Custom specs with absolute paths are
    used verbatim.
    """
    if os.path.isabs(spec.save_dir):
        return spec.save_dir
    return os.path.join(str(get_models_dir()), spec.save_dir)


class ModelDownloader:
    """Central registry & download helper for model assets."""

    registry: Dict[ModelID, ModelSpec] = {}

    @classmethod
    def register(cls, spec: ModelSpec):
        cls.registry[spec.id] = spec

    @classmethod
    def get(cls, model: Union[ModelID, ModelSpec]):
        spec = cls.registry[model] if isinstance(model, ModelID) else model
        _download_spec(spec)

    @classmethod
    def ensure(cls, models: Iterable[Union[ModelID, ModelSpec]]):
        for m in models:
            cls.get(m)

    # Path Helpers
    @classmethod
    def file_paths(cls, model: Union[ModelID, ModelSpec]) -> List[str]:
        """Ensure model is present then return absolute paths to all its files."""
        spec = cls.registry[model] if isinstance(model, ModelID) else model
        cls.get(spec.id)  # ensure downloaded
        save_dir = _resolve_save_dir(spec)
        paths: List[str] = []
        for remote_name in spec.files:
            local_name = spec.save_as.get(remote_name, remote_name) if spec.save_as else remote_name
            paths.append(os.path.join(save_dir, local_name))
        return paths

    @classmethod
    def primary_path(cls, model: Union[ModelID, ModelSpec]) -> str:
        """Return the first file path for a model (common for single-file specs)."""
        return cls.file_paths(model)[0]

    @classmethod
    def get_file_path(cls, model: Union[ModelID, ModelSpec], file_name: str) -> str:
        """Ensure model is present then return the absolute path for the requested file_name.

        Raises ValueError if the file_name is not part of the model spec.
        """
        spec = cls.registry[model] if isinstance(model, ModelID) else model
        # ensure downloaded
        cls.get(spec.id)
        # Accept either remote filename or local saved filename
        remote_name: Optional[str] = None
        local_name: Optional[str] = None

        if file_name in spec.files:
            remote_name = file_name
            local_name = spec.save_as.get(remote_name, remote_name) if spec.save_as else remote_name
        else:
            # Try to resolve as a local saved name
            if spec.save_as and file_name in spec.save_as.values():
                local_name = file_name
                # find corresponding remote name
                for r, l in spec.save_as.items():
                    if l == file_name:
                        remote_name = r
                        break
                if remote_name is None:
                    # Should not happen, but fallback
                    remote_name = file_name
            else:
                raise ValueError(f"File '{file_name}' is not declared for model {spec.id}")

        return os.path.join(_resolve_save_dir(spec), local_name)

    @classmethod
    def file_path_map(cls, model: Union[ModelID, ModelSpec]) -> Dict[str, str]:
        """Return a dict mapping each declared filename to its absolute path (ensures download)."""
        spec = cls.registry[model] if isinstance(model, ModelID) else model
        cls.get(spec.id)
        save_dir = _resolve_save_dir(spec)
        result: Dict[str, str] = {}
        for remote_name in spec.files:
            local_name = spec.save_as.get(remote_name, remote_name) if spec.save_as else remote_name
            result[local_name] = os.path.join(save_dir, local_name)
        return result

    @classmethod
    def is_downloaded(cls, model: Union[ModelID, ModelSpec]) -> bool:
        """Return True if all files for the model exist and match provided checksums (when present)."""
        spec = cls.registry[model] if isinstance(model, ModelID) else model
        save_dir = _resolve_save_dir(spec)
        for remote_name, expected_checksum in zip(spec.files, spec.sha256):
            local_name = spec.save_as.get(remote_name, remote_name) if spec.save_as else remote_name
            file_path = os.path.join(save_dir, local_name)
            if not os.path.exists(file_path):
                return False
            if expected_checksum:
                # verify checksum by detecting algorithm via length
                try:
                    if len(expected_checksum) == 64:
                        calc = calculate_sha256_checksum(file_path)
                    elif len(expected_checksum) == 32:
                        calc = calculate_md5_checksum(file_path)
                    else:
                        # unknown checksum format, skip verification
                        continue
                except Exception:
                    return False
                if calc != expected_checksum:
                    return False
        return True


# Core download implementations (shared)


def _download_single_file(
    file_url: str, file_path: str, expected_checksum: Optional[str], model_id: str = ""
):
    name = os.path.basename(file_path)
    msg = f'Downloading: "{file_url}" to {os.path.dirname(file_path)}\n'
    if sys.stderr:
        sys.stderr.write(msg)
    else:
        logger.info(msg.strip())
    notify_download_event("start", name, model_id=model_id, file_url=file_url, file_path=file_path)
    try:

        def _progress(downloaded: int, total: int):
            notify_download_event(
                "progress", name, model_id=model_id, downloaded=downloaded, total=total
            )

        download_url_to_file(
            file_url, file_path, hash_prefix=None, progress=True, progress_callback=_progress
        )
    except Exception:
        notify_download_event(
            "error",
            name,
            model_id=model_id,
            file_url=file_url,
            file_path=file_path,
            error_msg="Download failed",
        )
        raise
    notify_download_event("end", name, model_id=model_id)

    if expected_checksum:
        # Detect hash algorithm via length: 64=sha256, 32=md5
        if len(expected_checksum) == 64:
            algo = "sha256"
            calculated_checksum = calculate_sha256_checksum(file_path)
        elif len(expected_checksum) == 32:
            algo = "md5"
            calculated_checksum = calculate_md5_checksum(file_path)
        else:
            logger.warning(
                f"Unknown checksum length for {file_path} (len={len(expected_checksum)}). Skipping verification."
            )
            return

        if calculated_checksum == expected_checksum:
            logger.info(f"Download model success, {algo}: {calculated_checksum}")
        else:
            try:
                os.remove(file_path)
                logger.error(
                    f"Model {algo}: {calculated_checksum}, expected {algo}: {expected_checksum}, wrong model deleted. Please restart Scanflow."
                )
            except Exception:
                logger.error(
                    f"Model {algo}: {calculated_checksum}, expected {algo}: {expected_checksum}, please delete {file_path} and restart Scanflow."
                )
            raise RuntimeError(
                f"Model {algo} mismatch for {file_path}: got {calculated_checksum}, expected {expected_checksum}. "
                "Please delete the file and restart Scanflow or re-download the model."
            )


def _download_spec(spec: ModelSpec):
    save_dir = _resolve_save_dir(spec)
    if not os.path.exists(save_dir):
        os.makedirs(save_dir, exist_ok=True)
        logger.info(f"Created directory: {save_dir}")

    for remote_name, expected_checksum in zip(spec.files, spec.sha256):
        # Determine URL for remote filename
        if spec.additional_urls and remote_name in spec.additional_urls:
            file_url = spec.additional_urls[remote_name]
        else:
            file_url = f"{spec.url}{remote_name}"

        # Determine local save name
        local_name = spec.save_as.get(remote_name, remote_name) if spec.save_as else remote_name
        file_path = os.path.join(save_dir, local_name)

        if os.path.exists(file_path):
            # Skip checksum verification if no expected checksum is provided
            if expected_checksum is None:
                continue

            # Detect hash algorithm via length: 64=sha256, 32=md5
            try:
                if len(expected_checksum) == 64:
                    calculated = calculate_sha256_checksum(file_path)
                elif len(expected_checksum) == 32:
                    calculated = calculate_md5_checksum(file_path)
                else:
                    # Unknown checksum format: skip verification
                    logger.warning(
                        f"Unknown checksum format for {remote_name} (len={len(expected_checksum)}). Skipping verification."
                    )
                    continue
            except Exception:
                logger.warning(
                    f"Failed to calculate checksum for {local_name}. Skipping verification."
                )
                continue

            if calculated and calculated == expected_checksum:
                continue
            else:
                if calculated:
                    logger.warning(
                        f"Checksum mismatch for {local_name}. Expected {expected_checksum}, got {calculated}. Re-downloading..."
                    )

        _download_single_file(file_url, file_path, expected_checksum, model_id=spec.id.value)


# Registry population
def _register_defaults():

    ModelDownloader.register(
        ModelSpec(
            id=ModelID.MANGA_OCR_MOBILE_ONNX,
            url="https://huggingface.co/ogkalu/manga-ocr-mobile/resolve/main/",
            files=["encoder.onnx", "decoder_init.onnx", "decoder_step.onnx", "vocab.txt"],
            sha256=[
                "d1fb455a07c1508cc56a4f4e15e2ed74aca9a4d78fd220ecc0ff39625d67e1b3",
                "612f97e22848620fb36fcac611467689cb4213d91f2d84f6a19042ad57d475f1",
                "a244b814a3a669190f9eae737960997633597cfa055fa186347e872bee834bc9",
                "879d9a69df070dbdf143f64bb3daf73d367741980f18a2f6d08a12e68a598a11",
            ],
            save_dir=os.path.join("ocr", "manga-ocr-mobile-onnx"),
        )
    )

    ModelDownloader.register(
        ModelSpec(
            id=ModelID.MANGA_OCR_INT8_ONNX,
            url="https://huggingface.co/ogkalu/manga-ocr-onnx/resolve/main/",
            files=["encoder_model_int8.onnx", "decoder_model_int8.onnx", "vocab.txt"],
            sha256=[
                "0eaf2b867292a44700ce38ef028b90639a2e36fc4c18c2bcdd1de7409488adb3",
                "3ff0d4c34c4a66613d98ff93e0b17f22a7b09dfbeec195c3e4d6f595af3a6b6c",
                "5cb5c5586d98a2f331d9f8828e4586479b0611bfba5d8c3b6dadffc84d6a36a3",
            ],
            save_dir=os.path.join("ocr", "manga-ocr-base-onnx"),
        )
    )

    # Inpainting: AOT ONNX (compact, low-memory model)
    ModelDownloader.register(
        ModelSpec(
            id=ModelID.AOT_ONNX,
            url="https://huggingface.co/ogkalu/aot-inpainting/resolve/main/",
            files=["aot.onnx"],
            sha256=["ffd39ed8e2a275869d3b49180d030f0d8b8b9c2c20ed0e099ecd207201f0eada"],
            save_dir="inpainting",
        )
    )

    # Inpainting: LaMa ONNX (single file)
    ModelDownloader.register(
        ModelSpec(
            id=ModelID.LAMA_ONNX,
            url="https://huggingface.co/ogkalu/lama-manga-onnx-dynamic/resolve/main/",
            files=["lama-manga-dynamic.onnx"],
            sha256=["de31ffa5ba26916b8ea35319f6c12151ff9654d4261bccf0583a69bb095315f9"],
            save_dir="inpainting",
        )
    )

    ModelDownloader.register(
        ModelSpec(
            id=ModelID.RTDETR_INT8_ONNX,
            url="https://huggingface.co/ogkalu/comic-text-and-bubble-detector/resolve/main/",
            files=["detector-v4-s_int8.onnx"],
            sha256=["5fe9e4f576e49d4e7e8b0e029d6d3cdc252abd4694113e1cae120e62c931ea79"],
            save_dir="detection",
        )
    )

    # PPOCRv5 Detection Models
    ModelDownloader.register(
        ModelSpec(
            id=ModelID.PPOCR_V5_DET_MOBILE,
            url="https://huggingface.co/ogkalu/ppocr-v5-onnx/resolve/main/",
            files=["ch_PP-OCRv5_mobile_det.onnx"],
            sha256=["4d97c44a20d30a81aad087d6a396b08f786c4635742afc391f6621f5c6ae78ae"],
            save_dir=os.path.join("ocr", "ppocr-v5-onnx"),
        )
    )

    # PPOCRv5 Detection/Recognition Models - Torch

    ModelDownloader.register(
        ModelSpec(
            id=ModelID.PPOCR_V5_DET_SERVER,
            url="https://www.modelscope.cn/models/RapidAI/RapidOCR/resolve/v3.4.0/onnx/PP-OCRv5/det/",
            files=["ch_PP-OCRv5_server_det.onnx"],
            sha256=["0f8846b1d4bba223a2a2f9d9b44022fbc22cc019051a602b41a7fda9667e4cad"],
            save_dir=os.path.join("ocr", "ppocr-v5-onnx"),
        )
    )

    # PPOCRv5 Recognition Models - Chinese
    ModelDownloader.register(
        ModelSpec(
            id=ModelID.PPOCR_V5_REC_MOBILE,
            url="https://huggingface.co/ogkalu/ppocr-v5-onnx/resolve/main/",
            files=["ch_PP-OCRv5_rec_mobile_infer.onnx", "ppocrv5_dict.txt"],
            sha256=[
                "5825fc7ebf84ae7a412be049820b4d86d77620f204a041697b0494669b1742c5",
                "d1979e9f794c464c0d2e0b70a7fe14dd978e9dc644c0e71f14158cdf8342af1b",
            ],
            save_dir=os.path.join("ocr", "ppocr-v5-onnx"),
        )
    )

    ModelDownloader.register(
        ModelSpec(
            id=ModelID.PPOCR_V6_REC_SMALL,
            url="https://huggingface.co/ogkalu/ppocr-v6-onnx/resolve/main/",
            files=["PP-OCRv6_small_rec.onnx", "PP-OCRv6_small_rec.txt"],
            sha256=[
                "5435fd747c9e0efe15a96d0b378d5bd157e9492ed8fd80edf08f30d02fa24634",
                "b5f2bfe2bdd9448429e3e82b51c789775d9b42f2403d082b00662eb77e401c5d",
            ],
            save_dir=os.path.join("ocr", "ppocr-v6-onnx"),
        )
    )

    ModelDownloader.register(
        ModelSpec(
            id=ModelID.PPOCR_V5_REC_SERVER,
            url="https://www.modelscope.cn/models/RapidAI/RapidOCR/resolve/v3.4.0/onnx/PP-OCRv5/rec/",
            files=["ch_PP-OCRv5_rec_server_infer.onnx", "ppocrv5_dict.txt"],
            sha256=["e09385400eaaaef34ceff54aeb7c4f0f1fe014c27fa8b9905d4709b65746562a", None],
            save_dir=os.path.join("ocr", "ppocr-v5-onnx"),
            additional_urls={
                "ppocrv5_dict.txt": "https://www.modelscope.cn/models/RapidAI/RapidOCR/resolve/v3.4.0/paddle/PP-OCRv5/rec/ch_PP-OCRv5_rec_server_infer/ppocrv5_dict.txt"
            },
        )
    )

    # PPOCRv5 Recognition Models - English
    ModelDownloader.register(
        ModelSpec(
            id=ModelID.PPOCR_V5_REC_EN_MOBILE,
            url="https://huggingface.co/ogkalu/ppocr-v5-onnx/resolve/main/",
            files=["en_PP-OCRv5_rec_mobile_infer.onnx", "ppocrv5_en_dict.txt"],
            sha256=[
                "c3461add59bb4323ecba96a492ab75e06dda42467c9e3d0c18db5d1d21924be8",
                "e025a66d31f327ba0c232e03f407ae8d105e1e709e7ccb3f408aa778c24e70d6",
            ],
            save_dir=os.path.join("ocr", "ppocr-v5-onnx"),
        )
    )

    # PPOCRv5 Recognition Models - Korean
    ModelDownloader.register(
        ModelSpec(
            id=ModelID.PPOCR_V5_REC_KOREAN_MOBILE,
            url="https://huggingface.co/ogkalu/ppocr-v5-onnx/resolve/main/",
            files=["korean_PP-OCRv5_rec_mobile_infer.onnx", "ppocrv5_korean_dict.txt"],
            sha256=[
                "cd6e2ea50f6943ca7271eb8c56a877a5a90720b7047fe9c41a2e541a25773c9b",
                "a88071c68c01707489baa79ebe0405b7beb5cca229f4fc94cc3ef992328802d7",
            ],
            save_dir=os.path.join("ocr", "ppocr-v5-onnx"),
        )
    )

    # PPOCRv5 Recognition Models - Latin
    ModelDownloader.register(
        ModelSpec(
            id=ModelID.PPOCR_V5_REC_LATIN_MOBILE,
            url="https://huggingface.co/ogkalu/ppocr-v5-onnx/resolve/main/",
            files=["latin_PP-OCRv5_rec_mobile_infer.onnx", "ppocrv5_latin_dict.txt"],
            sha256=[
                "b20bd37c168a570f583afbc8cd7925603890efbcdc000a59e22c269d160b5f5a",
                "3c0a8a79b612653c25f765271714f71281e4e955962c153e272b7b8c1d2b13ff",
            ],
            save_dir=os.path.join("ocr", "ppocr-v5-onnx"),
        )
    )

    # PPOCRv5 Recognition Models - East Slavic (Russian)
    ModelDownloader.register(
        ModelSpec(
            id=ModelID.PPOCR_V5_REC_ESLAV_MOBILE,
            url="https://huggingface.co/ogkalu/ppocr-v5-onnx/resolve/main/",
            files=["eslav_PP-OCRv5_rec_mobile_infer.onnx", "ppocrv5_eslav_dict.txt"],
            sha256=[
                "08705d6721849b1347d26187f15a5e362c431963a2a62bfff4feac578c489aab",
                "3e95f1581557162870cacdba5af91a4c6be2890710d395b0c3c7578e7ee5e6eb",
            ],
            save_dir=os.path.join("ocr", "ppocr-v5-onnx"),
        )
    )

    # PPOCRv4 Classifier (for text orientation)

    # Script (OSD) Detection: Tesseract OSD LSTM model ported to ONNX
    ModelDownloader.register(
        ModelSpec(
            id=ModelID.OSD_SCRIPT_DETECTOR_ONNX,
            url="https://huggingface.co/ogkalu/image-script-identification/resolve/main/",
            files=["osd_lstm.onnx", "osd_labels.json"],
            sha256=[
                "b18e0c1479d9eb67394993098f7e1079c9a93ef6f7b0416ee333fccb865c6e72",
                "a1888156b005065039c356e13a7bbef1ec454b45bf6aaf18c11f4a59b1ee35c5",
            ],
            save_dir=os.path.join("detection", "script_id"),
        )
    )


_register_defaults()


# List of models that should always be ensured at startup (can be ModelID items)
mandatory_models: List[Union[ModelID, ModelSpec, Dict[str, Union[str, List[str]]]]] = []


# Utility to normalize mixed mandatory_models entries at startup
def ensure_mandatory_models():
    for m in mandatory_models:
        if isinstance(m, ModelSpec):
            ModelDownloader.get(m)
        else:  # Enum
            ModelDownloader.get(m)
