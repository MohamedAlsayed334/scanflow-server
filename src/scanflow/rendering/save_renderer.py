"""Offscreen Qt renderer for pages with translated text items."""

from PySide6 import QtCore, QtGui, QtWidgets

from scanflow import imkit as imk
import numpy as np

from .text_item import TextBlockItem
from .text.text_item_properties import TextItemProperties


class ImageSaveRenderer:
    """Render an RGB image plus serialized text-item states to a file/array.

    No project state, file materialization or GUI signals are involved.
    """

    def __init__(self, image: np.ndarray):
        self.rgb_image = image
        self.scene = QtWidgets.QGraphicsScene()

        self.qimage = self.img_array_to_qimage(image)
        self.pixmap = QtGui.QPixmap.fromImage(self.qimage)
        self.pixmap_item = QtWidgets.QGraphicsPixmapItem(self.pixmap)

        self.scene.setSceneRect(0, 0, self.qimage.width(), self.qimage.height())
        self.scene.addItem(self.pixmap_item)

    def close(self) -> None:
        """Drop Qt scene resources once the Page has been encoded."""
        self.scene.clear()
        self.pixmap_item = None
        self.pixmap = None
        self.qimage = None

    def img_array_to_qimage(self, rgb_img: np.ndarray) -> QtGui.QImage:
        height, width, channel = rgb_img.shape
        bytes_per_line = channel * width
        return QtGui.QImage(
            rgb_img.data, width, height, bytes_per_line, QtGui.QImage.Format.Format_RGB888
        )

    def add_state_to_image(self, state) -> None:
        """Add all text items described by a viewer state dict to the scene."""
        for text_block in state.get("text_items_state", []):
            text_props = TextItemProperties.from_dict(text_block)

            text_item = TextBlockItem(
                text=text_props.text,
                font_family=text_props.font_family,
                font_size=text_props.font_size,
                render_color=text_props.text_color,
                alignment=text_props.alignment,
                line_spacing=text_props.line_spacing,
                outline_color=text_props.outline_color,
                outline_width=text_props.outline_width,
                bold=text_props.bold,
                italic=text_props.italic,
                underline=text_props.underline,
                direction=text_props.direction,
            )

            text_item.set_text(text_props.text, text_props.width)
            if text_props.direction:
                text_item.set_direction(text_props.direction)
            if text_props.transform_origin:
                text_item.setTransformOriginPoint(
                    QtCore.QPointF(*text_props.transform_origin)
                )
            text_item.setPos(QtCore.QPointF(*text_props.position))
            text_item.setRotation(text_props.rotation)
            text_item.setScale(text_props.scale)
            text_item.set_vertical(bool(text_props.vertical))
            if text_props.vertical and text_item.layout is not None:
                item_width = text_props.width or text_item.boundingRect().width()
                item_height = text_props.height or text_item.boundingRect().height()
                text_item.layout.set_max_size(item_width, item_height)
            text_item.set_color(text_props.text_color)
            text_item.selection_outlines = text_props.selection_outlines.copy()
            text_item.update()

            self.scene.addItem(text_item)

    def _resolve_text_item_height(self, text_item_state):
        height = text_item_state.get("height")
        if isinstance(height, (int, float)):
            return float(height)

        try:
            text_props = TextItemProperties.from_dict(text_item_state)
            text_item = TextBlockItem(
                text=text_props.text,
                font_family=text_props.font_family,
                font_size=text_props.font_size,
                render_color=text_props.text_color,
                alignment=text_props.alignment,
                line_spacing=text_props.line_spacing,
                outline_color=text_props.outline_color,
                outline_width=text_props.outline_width,
                bold=text_props.bold,
                italic=text_props.italic,
                underline=text_props.underline,
                direction=text_props.direction,
            )
            text_item.set_text(text_props.text, text_props.width)
            if text_props.direction:
                text_item.set_direction(text_props.direction)
            text_item.set_vertical(bool(text_props.vertical))
            text_item.set_color(text_props.text_color)
            return float(text_item.boundingRect().height())
        except Exception:
            return None

    def render_to_image(self) -> np.ndarray:
        """Render the scene at 2x resolution and downsample to the page size."""
        scale_factor = 2
        original_size = self.pixmap.size()
        scaled_size = original_size * scale_factor

        qimage = QtGui.QImage(scaled_size, QtGui.QImage.Format.Format_ARGB32)
        qimage.fill(QtCore.Qt.transparent)

        painter = QtGui.QPainter(qimage)
        painter.setRenderHint(QtGui.QPainter.RenderHint.Antialiasing, True)
        painter.setRenderHint(QtGui.QPainter.RenderHint.TextAntialiasing, True)
        painter.setRenderHint(QtGui.QPainter.RenderHint.SmoothPixmapTransform, True)
        self.scene.render(painter)
        painter.end()

        qimage = qimage.scaled(
            original_size,
            QtCore.Qt.AspectRatioMode.KeepAspectRatio,
            QtCore.Qt.TransformationMode.SmoothTransformation,
        )
        qimage = qimage.convertToFormat(QtGui.QImage.Format.Format_RGB888)
        width = qimage.width()
        height = qimage.height()
        bytes_per_line = qimage.bytesPerLine()

        byte_count = qimage.sizeInBytes()
        expected_size = height * bytes_per_line
        if byte_count != expected_size:
            raise ValueError(
                f"Byte count mismatch: got {byte_count} but expected {expected_size}"
            )

        # Copy the bytes while the QImage is alive; a plain numpy view would
        # outlive the image's backing buffer once this method returns.
        ptr = qimage.constBits()
        arr = np.frombuffer(ptr, dtype=np.uint8).copy()
        arr = arr.reshape((height, bytes_per_line))[:, : width * 3]
        return arr.reshape((height, width, 3))

    def save_image(self, output_path: str) -> None:
        final_rgb = self.render_to_image()
        imk.write_image(output_path, final_rgb)

    def apply_patches(self, patches: list[dict]) -> None:
        """Apply in-memory inpainting patches (bbox + RGB image) to the page."""
        for patch in patches:
            x, y, w, h = patch["bbox"]
            patch_image = patch["image"]

            patch_qimage = self.img_array_to_qimage(patch_image)
            patch_pixmap = QtGui.QPixmap.fromImage(patch_qimage)
            patch_item = QtWidgets.QGraphicsPixmapItem(patch_pixmap, self.pixmap_item)
            patch_item.setPos(x, y)
            patch_item.setZValue(self.pixmap_item.zValue() + 0.5)
