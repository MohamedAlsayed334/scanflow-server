"""Image inpainting pipeline for the standalone server.

GUI-only flows (brush strokes, multi-page mapping, undo commands) were
removed; the fast bubble cleanup, hybrid patch/full-image selection and
patch extraction algorithms are preserved.
"""

import inspect
import logging
import time

from scanflow import imkit as imk
import numpy as np

from .aot import AOT
from .boxes import merge_overlapping_padded_boxes
from .lama import LaMa
from .schema import Config, HDStrategy
from ..utils.image_utils import (
    _bubble_encloses_text_block,
    build_block_mask_data,
    build_bubble_clip_mask,
    clip_mask_components_to_bubble,
)
from ..utils.textblock import adjust_text_line_coordinates

logger = logging.getLogger(__name__)

FAST_FILL_BUBBLE_INSET = 7


def call_inpaint_image(
    inpainting_handler, image: np.ndarray, mask: np.ndarray, config, blk_list: list | None = None
):
    inpaint_image = inpainting_handler.inpaint_image
    try:
        parameters = inspect.signature(inpaint_image).parameters
        accepts_blk_list = "blk_list" in parameters or any(
            param.kind == inspect.Parameter.VAR_KEYWORD for param in parameters.values()
        )
    except (TypeError, ValueError):
        accepts_blk_list = True

    if accepts_blk_list:
        return inpaint_image(image, mask, config, blk_list=blk_list)
    return inpaint_image(image, mask, config)


class InpaintingHandler:
    """Handles image inpainting without any GUI state."""

    def __init__(
        self,
        config: Config | dict | None = None,
        *,
        model_name: str = "lama",
        session_factory=None,
    ):
        if model_name not in {"aot", "lama"}:
            raise ValueError(f"Unsupported inpainting model: {model_name!r}")
        self.config = config or Config()
        self.model_name = model_name
        self.inpainter_cache = None
        self.session_factory = session_factory

    def _resolve_config(self, config: Config | dict | None = None) -> Config:
        if config is None:
            config = self.config
        if isinstance(config, Config):
            return config
        if isinstance(config, dict):
            data = dict(config)
            strategy = data.pop("strategy", None)
            if strategy is not None:
                data["hd_strategy"] = HDStrategy(strategy)
            return Config(**data)
        return config

    def _ensure_inpainter(self):
        if self.inpainter_cache is None:
            logger.info("pre-inpaint: initializing %s on CPU", self.model_name)
            t0 = time.time()
            model_cls = AOT if self.model_name == "aot" else LaMa
            self.inpainter_cache = model_cls("cpu", session_factory=self.session_factory)
            logger.info("pre-inpaint: inpainter initialized in %.2fs", time.time() - t0)
        return self.inpainter_cache

    def release(self):
        """Close the LaMa session and drop the cached inpainter."""
        inpainter = self.inpainter_cache
        self.inpainter_cache = None
        if inpainter is not None:
            close = getattr(inpainter, "close", None)
            if callable(close):
                close()

    def manual_inpaint(self, image: np.ndarray, mask: np.ndarray, blk_list: list | None = None):
        """Inpaint an RGB image with an explicit mask and return an RGB image."""
        if image is None or mask is None:
            return None
        config = self._resolve_config()
        inpainted = self.inpaint_image(image, mask, config, blk_list=blk_list)
        return imk.convert_scale_abs(inpainted)

    def _get_regular_patches(self, mask: np.ndarray, inpainted_image: np.ndarray):
        contours, _ = imk.find_contours(mask)
        if not contours:
            return []
        boxes = [imk.bounding_rect(c) for c in contours]
        merged_boxes = merge_overlapping_padded_boxes(boxes, inpainted_image.shape, pad=8)
        if len(merged_boxes) < len(boxes):
            logger.info(
                "Inpaint hybrid: merged %d mask contours into %d output patches",
                len(boxes),
                len(merged_boxes),
            )
        patches = []
        for x1, y1, x2, y2 in merged_boxes:
            w = x2 - x1
            h = y2 - y1
            patch = inpainted_image[y1:y2, x1:x2]
            patches.append({"bbox": [x1, y1, w, h], "image": patch.copy()})
        return patches

    def _inpaint_full_image(self, image: np.ndarray, mask: np.ndarray, config):
        if image is None:
            return None
        if mask is None or not np.any(mask):
            return image.copy()
        return self.inpainter_cache(image, mask, config)

    def _inpaint_by_patches(self, image: np.ndarray, mask: np.ndarray, config):
        inpainted_image = image.copy()
        contours, _ = imk.find_contours(mask)

        if not contours:
            return inpainted_image

        # 1. Extract and merge bounding boxes
        boxes = [imk.bounding_rect(c) for c in contours]
        merged_boxes = merge_overlapping_padded_boxes(boxes, image.shape)

        # 2. Patch inference
        for x1, y1, x2, y2 in merged_boxes:
            img_patch = image[y1:y2, x1:x2]
            mask_patch = mask[y1:y2, x1:x2]

            patch_inpainted = self.inpainter_cache(img_patch, mask_patch, config)
            inpainted_image[y1:y2, x1:x2] = patch_inpainted

        return inpainted_image

    def _get_fast_fill_regions(
        self,
        block,
        bounds: tuple[int, int, int, int],
        crop_mask: np.ndarray,
        residual_crop: np.ndarray,
        image: np.ndarray | None = None,
    ) -> tuple[np.ndarray, np.ndarray] | tuple[None, None]:
        if getattr(block, "text_class", None) != "text_bubble":
            return None, None
        if crop_mask is None or residual_crop is None:
            return None, None

        masked_region = (crop_mask > 0) & (residual_crop > 0)
        if not np.any(masked_region):
            return None, None

        h, w = crop_mask.shape[:2]
        x1, y1, _, _ = bounds
        background_region = crop_mask == 0

        bubble_xyxy = getattr(block, "bubble_xyxy", None)
        if bubble_xyxy is not None:
            bubble_clip = build_bubble_clip_mask(
                (h, w),
                bounds,
                bubble_xyxy,
                inset=FAST_FILL_BUBBLE_INSET,
                image=image,
                seed_bbox=getattr(block, "xyxy", None),
            )
            if bubble_clip is not None:
                clipped_bg = background_region & bubble_clip
                if np.count_nonzero(clipped_bg) >= 32:
                    background_region = clipped_bg

        text_bounds = getattr(block, "xyxy", None)
        if text_bounds is not None:
            tx1, ty1, tx2, ty2 = [int(round(float(v))) for v in text_bounds]
            lx1 = max(0, min(w, tx1 - x1))
            ly1 = max(0, min(h, ty1 - y1))
            lx2 = max(lx1, min(w, tx2 - x1))
            ly2 = max(ly1, min(h, ty2 - y1))
            block_region = np.zeros((h, w), dtype=bool)
            if lx2 > lx1 and ly2 > ly1:
                block_region[ly1:ly2, lx1:lx2] = True
                # When the user stroke falls on the text itself, prefer sampling
                # only from the text block background. When the stroke is elsewhere
                # in the bubble, keep the full bubble background so those strokes
                # can still be fast-filled instead of falling through to NN inpaint.
                masked_in_text = masked_region & block_region
                masked_pixels = int(np.count_nonzero(masked_region))
                masked_in_text_pixels = int(np.count_nonzero(masked_in_text))
                overlap_ratio = (
                    masked_in_text_pixels / float(masked_pixels) if masked_pixels > 0 else 0.0
                )
                if masked_in_text_pixels >= 8 and overlap_ratio >= 0.6:
                    block_background = background_region & block_region
                    if np.count_nonzero(block_background) >= 32:
                        background_region = block_background

        # Drop a thin halo around the mask so antialiased glyph edges do not vote as background.
        halo_kernel = np.ones((3, 3), np.uint8)
        halo = imk.dilate((crop_mask > 0).astype(np.uint8), halo_kernel, iterations=1) > 0
        safe_background = background_region & ~halo
        if np.count_nonzero(safe_background) >= 32:
            background_region = safe_background

        if np.count_nonzero(background_region) < 32:
            return None, None
        return masked_region, background_region

    def _get_fast_fill_bounds(self, block, image: np.ndarray) -> tuple[int, int, int, int] | None:
        base_bounds = getattr(block, "xyxy", None)
        if base_bounds is None or len(base_bounds) < 4:
            return None

        if getattr(block, "text_class", None) == "text_bubble":
            bubble_bounds = getattr(block, "bubble_xyxy", None)
            if bubble_bounds is not None and len(bubble_bounds) >= 4:
                return adjust_text_line_coordinates(bubble_bounds, 10, 10, image)

        return adjust_text_line_coordinates(base_bounds, 10, 10, image)

    @staticmethod
    def _same_bounds(
        lhs: tuple[int, int, int, int] | None,
        rhs: tuple[int, int, int, int] | None,
    ) -> bool:
        if lhs is None or rhs is None:
            return lhs is rhs
        return tuple(int(v) for v in lhs) == tuple(int(v) for v in rhs)

    def _format_block_debug_label(self, block) -> str:
        text_bounds = getattr(block, "xyxy", None)
        bubble_bounds = getattr(block, "bubble_xyxy", None)
        return (
            f"class={getattr(block, 'text_class', None)} "
            f"text={tuple(int(round(float(v))) for v in text_bounds) if text_bounds is not None else None} "
            f"bubble={tuple(int(round(float(v))) for v in bubble_bounds) if bubble_bounds is not None else None}"
        )

    def _summarize_mask_overlap_with_blocks(
        self,
        mask: np.ndarray,
        blk_list: list | None,
        image: np.ndarray,
    ) -> list[str]:
        if mask is None or not np.any(mask) or not blk_list:
            return []

        summaries: list[str] = []
        for idx, block in enumerate(blk_list):
            bounds = self._get_fast_fill_bounds(block, image)
            if bounds is None:
                continue
            x1, y1, x2, y2 = bounds
            overlap = int(np.count_nonzero(mask[y1:y2, x1:x2]))
            if overlap <= 0:
                continue
            summaries.append(
                f"block[{idx}] overlap={overlap} bounds={(x1, y1, x2, y2)} {self._format_block_debug_label(block)}"
            )
        return summaries

    def _estimate_fast_fill_color(
        self,
        crop: np.ndarray,
        masked_region: np.ndarray,
        background_region: np.ndarray,
    ) -> tuple[np.ndarray | None, str]:
        if crop.size == 0 or not np.any(masked_region) or not np.any(background_region):
            return None, "empty-crop-or-regions"

        background_pixels = crop[background_region]
        if background_pixels.shape[0] < 64:
            return None, f"background-too-small:{background_pixels.shape[0]}"

        masked_ratio = float(np.count_nonzero(masked_region)) / float(
            np.count_nonzero(masked_region | background_region)
        )
        if masked_ratio > 0.90:
            return None, f"masked-ratio-too-high:{masked_ratio:.3f}"

        pixels = background_pixels.reshape(-1, 3)
        pixels_u16 = pixels.astype(np.uint16)
        quantized = pixels_u16 // 16
        keys = (quantized[:, 0] << 8) | (quantized[:, 1] << 4) | quantized[:, 2]
        unique_keys, inverse, counts = np.unique(keys, return_inverse=True, return_counts=True)
        if unique_keys.size == 0:
            return None, "no-quantized-clusters"

        min_cluster = max(48, int(pixels.shape[0] * 0.015))
        order = np.argsort(counts)[::-1][:16]
        candidates = []
        for key_index in order:
            count = int(counts[key_index])
            if count < min_cluster:
                continue
            cluster = pixels[inverse == key_index].astype(np.float32)
            if cluster.size == 0:
                continue
            median = np.median(cluster, axis=0)
            p10 = np.percentile(cluster, 10, axis=0)
            p90 = np.percentile(cluster, 90, axis=0)
            spread = p90 - p10
            candidates.append(
                {
                    "count": count,
                    "coverage": count / float(pixels.shape[0]),
                    "median": median,
                    "brightness": float(np.mean(median)),
                    "spread": float(np.max(spread)),
                }
            )

        if not candidates:
            return None, f"no-candidates:min_cluster={min_cluster}"

        candidates.sort(key=lambda item: item["count"], reverse=True)
        largest = candidates[0]
        bright_candidates = [
            item
            for item in candidates
            if item["brightness"] >= 150.0
            and item["count"] >= max(min_cluster, int(largest["count"] * 0.12))
        ]
        selected = (
            max(bright_candidates, key=lambda item: item["count"]) if bright_candidates else largest
        )

        # Check if the selected color dominates the background region, ignoring dark outlines/borders for light bubbles
        selected_brightness = selected["brightness"]
        if selected_brightness >= 80.0:
            pixel_brightness = 0.299 * pixels[:, 0] + 0.587 * pixels[:, 1] + 0.114 * pixels[:, 2]
            valid_pixels = pixels[pixel_brightness >= 50.0]
        else:
            valid_pixels = pixels

        if valid_pixels.size == 0:
            valid_pixels = pixels

        diff = np.abs(valid_pixels - selected["median"])
        is_close = np.all(diff <= 15, axis=1)
        neighborhood_coverage = np.count_nonzero(is_close) / float(valid_pixels.shape[0])

        if neighborhood_coverage < 0.78:
            return None, f"selected-too-low-coverage:coverage={neighborhood_coverage:.3f}"
        if selected["count"] < 96 and selected["coverage"] < 0.03:
            return (
                None,
                f"selected-too-small:count={selected['count']},coverage={selected['coverage']:.3f}",
            )
        if selected["spread"] > 36.0:
            return None, f"selected-too-wide:spread={selected['spread']:.3f}"

        return selected["median"], (
            "ok:"
            f"count={selected['count']},coverage={selected['coverage']:.3f},"
            f"brightness={selected['brightness']:.1f},spread={selected['spread']:.1f}"
        )

    def _apply_fast_bubble_cleanup(
        self,
        image: np.ndarray,
        mask: np.ndarray,
        blk_list: list | None,
    ) -> tuple[np.ndarray, np.ndarray, int]:
        if image is None or mask is None or not np.any(mask) or not blk_list:
            return image.copy(), mask.copy(), 0

        cleaned_image = image.copy()
        residual_mask = mask.copy()
        cleaned_blocks = 0

        page_area = float(image.shape[0] * image.shape[1]) if image.size > 0 else 1.0
        for idx, block in enumerate(blk_list):
            if getattr(block, "xyxy", None) is None or len(block.xyxy) < 4:
                continue
            bubble_xyxy = getattr(block, "bubble_xyxy", None)
            if getattr(block, "text_class", None) != "text_bubble" or bubble_xyxy is None:
                continue
            if len(bubble_xyxy) >= 4:
                bx1, by1, bx2, by2 = (float(v) for v in bubble_xyxy[:4])
                bubble_area = max(0.0, bx2 - bx1) * max(0.0, by2 - by1)
                if bubble_area > 0.45 * page_area or not _bubble_encloses_text_block(block):
                    continue
            bounds = self._get_fast_fill_bounds(block, image)
            if bounds is None:
                continue
            x1, y1, x2, y2 = bounds
            residual_crop = residual_mask[y1:y2, x1:x2]
            if not np.any(residual_crop):
                continue
            crop_mask = np.where(residual_crop > 0, 255, 0).astype(np.uint8)
            if (
                getattr(block, "text_class", None) == "text_bubble"
                and getattr(block, "bubble_xyxy", None) is not None
            ):
                crop_mask = clip_mask_components_to_bubble(
                    crop_mask,
                    bounds,
                    block.bubble_xyxy,
                    inset=FAST_FILL_BUBBLE_INSET,
                    image=image,
                    seed_bbox=block.xyxy,
                )

            initial_overlap = int(np.count_nonzero(crop_mask))
            if initial_overlap <= 0:
                continue
            success, reason = self._fast_fill_block(
                cleaned_image, residual_mask, block, bounds, crop_mask
            )
            if not success:
                fallback_mask, fallback_bounds = build_block_mask_data(
                    image,
                    block,
                    require_text_or_translation=False,
                    clip_to_bubble=True,
                )
                if fallback_mask is None or fallback_bounds is None:
                    logger.info(
                        "Inpaint fast-fill: block[%d] failed without fallback mask (%s) overlap=%d reason=%s",
                        idx,
                        self._format_block_debug_label(block),
                        initial_overlap,
                        reason,
                    )
                    continue
                success, fallback_reason = self._fast_fill_block(
                    cleaned_image,
                    residual_mask,
                    block,
                    fallback_bounds,
                    fallback_mask,
                )
                if not success:
                    logger.info(
                        "Inpaint fast-fill: block[%d] failed (%s) overlap=%d primary=%s fallback=%s fallback_bounds=%s",
                        idx,
                        self._format_block_debug_label(block),
                        initial_overlap,
                        reason,
                        fallback_reason,
                        fallback_bounds,
                    )
                    continue
                reason = f"fallback:{fallback_reason}"

                # If fallback only covered the text region, retry the wider bubble
                # bounds against the remaining residual. That catches user brush
                # strokes on bubble background after the text itself has been cleared.
                if not self._same_bounds(bounds, fallback_bounds):
                    retry_crop = residual_mask[y1:y2, x1:x2]
                    if np.any(retry_crop):
                        retry_mask = np.where(retry_crop > 0, 255, 0).astype(np.uint8)
                        retry_success, retry_reason = self._fast_fill_block(
                            cleaned_image,
                            residual_mask,
                            block,
                            bounds,
                            retry_mask,
                        )
                        if retry_success:
                            reason = f"{reason}+retry:{retry_reason}"
                        else:
                            reason = f"{reason}+retry_failed:{retry_reason}"

            cleaned_blocks += 1
            remaining_overlap = int(np.count_nonzero(residual_mask[y1:y2, x1:x2]))
            logger.info(
                "Inpaint fast-fill: block[%d] cleaned overlap=%d remaining=%d bounds=%s %s reason=%s",
                idx,
                initial_overlap,
                remaining_overlap,
                bounds,
                self._format_block_debug_label(block),
                reason,
            )

        return cleaned_image, residual_mask, cleaned_blocks

    def _fast_fill_block(
        self,
        cleaned_image: np.ndarray,
        residual_mask: np.ndarray,
        block,
        bounds: tuple[int, int, int, int],
        crop_mask: np.ndarray,
    ) -> tuple[bool, str]:
        x1, y1, x2, y2 = bounds
        crop = cleaned_image[y1:y2, x1:x2]
        residual_crop = residual_mask[y1:y2, x1:x2]
        masked_region, background_region = self._get_fast_fill_regions(
            block, bounds, crop_mask, residual_crop, image=cleaned_image
        )
        if masked_region is None or background_region is None:
            return False, "invalid-regions"

        fill_color, color_reason = self._estimate_fast_fill_color(
            crop, masked_region, background_region
        )
        if fill_color is None:
            return False, color_reason

        fill_region = self._get_associated_residual_components(residual_crop, masked_region)

        if (
            getattr(block, "text_class", None) == "text_bubble"
            and getattr(block, "bubble_xyxy", None) is not None
        ):
            bubble_mask = build_bubble_clip_mask(
                fill_region.shape[:2],
                bounds,
                block.bubble_xyxy,
                inset=FAST_FILL_BUBBLE_INSET,
                image=cleaned_image,
                seed_bbox=block.xyxy,
            )
            if bubble_mask is not None:
                num_labels, labeled_fill = imk.connected_components(fill_region, connectivity=4)
                overlapping_labels = np.unique(labeled_fill[bubble_mask])
                keep_labels = overlapping_labels[overlapping_labels > 0]
                if keep_labels.size > 0:
                    fill_region = np.isin(labeled_fill, keep_labels)
                else:
                    fill_region = np.zeros_like(fill_region)
        else:
            bubble_mask = None

        soft_mask = (
            imk.gaussian_blur(fill_region.astype(np.uint8) * 255, 1.0).astype(np.float32) / 255.0
        )
        soft_mask = np.clip(soft_mask, 0.0, 1.0)[..., np.newaxis]

        if bubble_mask is not None:
            soft_mask = soft_mask * bubble_mask[..., np.newaxis]
        crop_f = crop.astype(np.float32)
        fill_rgb = np.broadcast_to(fill_color, crop.shape).astype(np.float32)
        blended = crop_f * (1.0 - soft_mask) + fill_rgb * soft_mask
        cleaned_image[y1:y2, x1:x2] = np.clip(np.round(blended), 0, 255).astype(np.uint8)
        residual_crop[fill_region] = 0
        return True, color_reason

    def _get_associated_residual_components(
        self, residual_crop: np.ndarray, masked_region: np.ndarray
    ) -> np.ndarray:
        residual_binary = (residual_crop > 0).astype(np.uint8)
        if not np.any(residual_binary):
            return masked_region

        num_labels, labels, _stats, _centroids = imk.connected_components_with_stats(
            residual_binary,
            connectivity=8,
        )
        if num_labels <= 1:
            return residual_binary > 0

        near_mask = (
            imk.dilate(
                masked_region.astype(np.uint8),
                np.ones((17, 17), np.uint8),
                iterations=1,
            )
            > 0
        )
        overlap = near_mask & (labels > 0)
        overlap_labels = np.unique(labels[overlap])
        if overlap_labels.size == 0:
            return masked_region

        return np.isin(labels, overlap_labels)

    def _drop_tiny_residual_components(
        self, mask: np.ndarray, max_component_area: int = 12
    ) -> tuple[np.ndarray, int]:
        if mask is None or not np.any(mask):
            return mask, 0

        binary = (mask > 0).astype(np.uint8)
        num_labels, labels, stats, _centroids = imk.connected_components_with_stats(
            binary,
            connectivity=8,
        )
        if num_labels <= 1:
            return mask, 0

        pruned = mask.copy()
        dropped_pixels = 0
        for label in range(1, num_labels):
            area = int(stats[label, imk.CC_STAT_AREA])
            if area <= max_component_area:
                component = labels == label
                dropped_pixels += int(np.count_nonzero(pruned[component]))
                pruned[component] = 0

        return pruned, dropped_pixels

    def _residual_component_summary(
        self, mask: np.ndarray
    ) -> tuple[int, int, tuple[int, int, int, int] | None]:
        if mask is None or not np.any(mask):
            return 0, 0, None

        binary = (mask > 0).astype(np.uint8)
        num_labels, _labels, stats, _centroids = imk.connected_components_with_stats(
            binary,
            connectivity=8,
        )
        if num_labels <= 1:
            return 0, 0, None

        areas = stats[1:, imk.CC_STAT_AREA]
        largest_offset = int(np.argmax(areas))
        label = largest_offset + 1
        x = int(stats[label, imk.CC_STAT_LEFT])
        y = int(stats[label, imk.CC_STAT_TOP])
        w = int(stats[label, imk.CC_STAT_WIDTH])
        h = int(stats[label, imk.CC_STAT_HEIGHT])
        return num_labels - 1, int(stats[label, imk.CC_STAT_AREA]), (x, y, w, h)

    def inpaint_image(
        self, image: np.ndarray, mask: np.ndarray, config, blk_list: list | None = None
    ) -> np.ndarray:
        """
        Intelligently chooses between full-image and patch-based inpainting
        based on image size, number of text blocks, and total mask area.
        """
        if image is None:
            return None
        if mask is None or not np.any(mask):
            return image.copy()

        working_image, working_mask, cleaned_blocks = self._apply_fast_bubble_cleanup(
            image, mask, blk_list
        )
        if cleaned_blocks:
            logger.info("Inpaint hybrid: fast-cleaned %d bubble blocks", cleaned_blocks)
            working_mask, dropped_pixels = self._drop_tiny_residual_components(working_mask)
            if dropped_pixels:
                logger.info(
                    "Inpaint hybrid: discarded %d tiny residual mask pixels after fast cleanup",
                    dropped_pixels,
                )
        if working_mask is None or not np.any(working_mask):
            return working_image

        contours, _ = imk.find_contours(working_mask)
        if not contours:
            return working_image

        if cleaned_blocks:
            component_count, largest_area, largest_bbox = self._residual_component_summary(
                working_mask
            )
            overlap_summary = self._summarize_mask_overlap_with_blocks(
                working_mask, blk_list, image
            )
            logger.info(
                "Inpaint hybrid: residual mask remains after fast cleanup; running NN inpainting "
                "(components=%d, largest_area=%d, largest_bbox=%s, overlaps=%s)",
                component_count,
                largest_area,
                largest_bbox,
                overlap_summary[:5],
            )

        if self.inpainter_cache is None:
            self._ensure_inpainter()

        if getattr(self.inpainter_cache, "force_full_image_inpainting", False):
            logger.info("Inpaint hybrid: FULL-IMAGE forced by inpainter")
            return self._inpaint_full_image(working_image, working_mask, config)

        boxes = [imk.bounding_rect(c) for c in contours]
        merged_boxes = merge_overlapping_padded_boxes(boxes, working_image.shape)
        num_patches = len(merged_boxes)

        if num_patches == 0:
            return working_image

        # Calculate mathematically modeled cost comparison:
        # 1. Calculate the scaled dimension of the full image based on actual configuration
        h_img, w_img = working_image.shape[:2]
        hd_strategy = getattr(config, "hd_strategy", "Resize")
        if hd_strategy == "Resize":
            max_size = getattr(config, "hd_strategy_resize_limit", 1024)
        elif hd_strategy == "Original":
            max_size = max(h_img, w_img)
        else:
            max_size = 1024  # Fallback

        scale = min(1.0, max_size / max(h_img, w_img))
        full_w = max(1, int(round(w_img * scale)))
        full_h = max(1, int(round(h_img * scale)))
        full_pixels = full_w * full_h

        # 2. Calculate the cumulative effective pixels processed by all patches,
        # accounting for minimum dimensions (128px) and padding modules (8px).
        total_patch_pixels = 0
        for x1, y1, x2, y2 in merged_boxes:
            w = max(0, x2 - x1)
            h = max(0, y2 - y1)
            eff_w = max(128, int(np.ceil(w / 8.0) * 8))
            eff_h = max(128, int(np.ceil(h / 8.0) * 8))
            total_patch_pixels += eff_w * eff_h

        # 3. Add a cost penalty for session run overhead (approx. 50,000 pixels worth of CPU/GPU time per extra patch)
        session_overhead_penalty = (num_patches - 1) * 50000
        estimated_patch_cost = total_patch_pixels + session_overhead_penalty

        # Choose full-image only when patches cover most of the page or cost exceeds full-image.
        # On pages larger than 512px, strongly prefer patch-based execution so CPU/RAM stay bounded
        # and native resolution is preserved.
        area_ratio = (sum((x2 - x1) * (y2 - y1) for x1, y1, x2, y2 in merged_boxes)) / (
            w_img * h_img
        )
        scale_factor = 1.5 if max(h_img, w_img) > 512 else 1.0
        use_patches = area_ratio < 0.55 and estimated_patch_cost < (full_pixels * scale_factor)

        if use_patches:
            logger.info(
                "Inpaint hybrid: PATCH-BASED (patches=%d, ratio=%.2f%%, size=%dx%d)",
                num_patches,
                area_ratio * 100,
                w_img,
                h_img,
            )
            return self._inpaint_by_patches(working_image, working_mask, config)
        else:
            logger.info(
                "Inpaint hybrid: FULL-IMAGE (patches=%d, ratio=%.2f%%, size=%dx%d)",
                num_patches,
                area_ratio * 100,
                w_img,
                h_img,
            )
            return self._inpaint_full_image(working_image, working_mask, config)

    def get_inpainted_patches(self, mask: np.ndarray, inpainted_image: np.ndarray):
        """Return inpainted regions as {'bbox': [x, y, w, h], 'image': ndarray} dicts."""
        contours, _ = imk.find_contours(mask)
        patches = []
        boxes = [imk.bounding_rect(c) for c in contours]
        merged_boxes = merge_overlapping_padded_boxes(boxes, inpainted_image.shape, pad=8)
        if len(merged_boxes) < len(boxes):
            logger.info(
                "Inpaint hybrid: merged %d mask contours into %d output patches",
                len(boxes),
                len(merged_boxes),
            )
        for x1, y1, x2, y2 in merged_boxes:
            w = x2 - x1
            h = y2 - y1
            patch = inpainted_image[y1:y2, x1:x2]
            patches.append(
                {
                    "bbox": [x1, y1, w, h],
                    "image": patch.copy(),
                }
            )

        return patches

    def inpaint(self, image: np.ndarray, mask: np.ndarray, blk_list: list | None = None):
        """Inpaint ``image`` and return the extracted patches."""
        painted = self.manual_inpaint(image, mask, blk_list)
        return self.get_inpainted_patches(mask, painted)
