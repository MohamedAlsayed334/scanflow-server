from .aot import AOT
from .boxes import merge_overlapping_padded_boxes
from .handler import InpaintingHandler
from .lama import LaMa
from .schema import Config, HDStrategy

SUPPORTED_INPAINT_MODELS = frozenset({"aot", "lama"})

__all__ = [
    "AOT",
    "Config",
    "HDStrategy",
    "InpaintingHandler",
    "LaMa",
    "SUPPORTED_INPAINT_MODELS",
    "merge_overlapping_padded_boxes",
]
