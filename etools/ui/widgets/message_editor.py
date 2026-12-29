"""Reflection-based Protobuf message builder. Parse into a fresh message on apply."""

from __future__ import annotations

import json

from google.protobuf import text_format
from google.protobuf.descriptor import FieldDescriptor as F
from google.protobuf.descriptor_pb2 import FieldDescriptorProto
from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QComboBox,
    QDialog,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
)

from etools.core.proto_codec import message_class, message_names
from etools.i18n import tr


def is_map(field):
    return bool(field.message_type and field.message_type.GetOptions().map_entry)


class MessageEditor(QDialog):
    def __init__(self, page):
        super().__init__(page)
        self.page = page
        self.path = page.path.text().strip()
        self.resize(920, 620)
        self.setWindowTitle(tr("bench.editor"))
        layout = QVBoxLayout(self)
        top = QHBoxLayout()
        self.types = QComboBox()
        self.types.addItems(message_names(self.path))
        if not self.types.count():
            raise ValueError("No messages")
        self.types.setCurrentText(page.message.text().strip())
        top.addWidget(self.types, 1)
        for key, fn in (
            ("import", self.load),
            ("plus", self.add),
            ("minus", self.remove),
            ("apply", self.apply),
        ):
            btn = QPushButton(tr("bench." + key))
            if key == "apply":
                btn.setObjectName("accent")
            btn.clicked.connect(fn)
            top.addWidget(btn)
        layout.addLayout(top)
        layout.addWidget(QLabel(tr("bench.edit_tip")))
        self.tree = QTreeWidget()
        self.tree.setHeaderLabels([tr("bench.field"), tr("bench.type"), tr("bench.value")])
        self.tree.setColumnWidth(0, 300)
        self.tree.setColumnWidth(1, 170)
        self.tree.setAlternatingRowColors(True)
        layout.addWidget(self.tree)
        self.status = QLabel()
        self.status.setTextFormat(Qt.PlainText)
        self.status.setWordWrap(True)
        layout.addWidget(self.status)
        self.tree.itemChanged.connect(self.changed)
        self.tree.itemExpanded.connect(self.expand)
        self.types.currentIndexChanged.connect(self.build)
        self.build()
        if page.text.toPlainText().strip() and self.types.currentText() == page.message.text():
            self.load()

    def load(self):
        try:
            msg = text_format.Parse(self.page.text.toPlainText(), self.cls())
            self.build(msg=msg)
        except (ValueError, text_format.ParseError) as exc:
            self.status.setText(str(exc))

    def build(self, *_, msg=None):
        self.tree.clear()
        self.status.clear()
        self.count = 0
        self.truncated = False
        self.cls = message_class(self.path, self.types.currentText())
        try:
            self.populate(self.tree.invisibleRootItem(), self.cls.DESCRIPTOR, msg, 0)
        except ValueError as exc:
            self.status.setText(str(exc))

    def populate(self, parent, desc, msg, depth):
        present = {f.name: v for f, v in msg.ListFields()} if msg is not None else {}
        for f in desc.fields:
            value = present.get(f.name)
            if f.is_repeated:
                group = self.node(parent, f, depth, None, container=True)
                if value is not None:
                    entries = (
                        ({"key": k, "value": v} for k, v in value.items()) if is_map(f) else value
                    )
                    for v in entries:
                        self.node(group, f, depth, v)
                    group.setExpanded(True)
            else:
                self.node(parent, f, depth, value)

    def node(self, parent, f, depth, value, container=False):
        if self.count >= 1500 or depth > 16:
            self.truncated = True
            raise ValueError("Message too large or deeply nested")
        self.count += 1
        kind = (
            f.message_type.name
            if f.message_type
            else f.enum_type.name
            if f.enum_type
            else FieldDescriptorProto.Type.Name(f.type)[5:].lower()
        )
        group = f.containing_oneof
        name = f.name + (f"  ·  {group.name}" if group else "")
        if f.is_repeated and not container:
            name = f"[{parent.childCount()}]"
        node = QTreeWidgetItem(parent, [name, kind + (" []" if container else "")])
        node.field = f
        node.container = container
        node.depth = depth
        node.setToolTip(0, f.full_name)
        if container:
            return node
        node.setCheckState(0, Qt.Checked if value is not None or f.is_required else Qt.Unchecked)
        if f.message_type:
            node.setChildIndicatorPolicy(QTreeWidgetItem.ShowIndicator)
            if value is not None:
                if is_map(f):
                    for child in f.message_type.fields:
                        self.node(node, child, depth + 1, value[child.name])
                else:
                    self.populate(node, f.message_type, value, depth + 1)
                node.setExpanded(True)
            return node
        if f.enum_type or f.type == F.TYPE_BOOL:
            edit = QComboBox()
            options = list(f.enum_type.values_by_name) if f.enum_type else ["false", "true"]
            edit.addItems(options)
            if value is not None:
                if f.enum_type:
                    v = f.enum_type.values_by_number.get(value)
                    if v is None:
                        edit.addItem(str(value))
                    edit.setCurrentText(v.name if v else str(value))
                else:
                    edit.setCurrentText(str(value).lower())
            edit.currentIndexChanged.connect(lambda *_: self.check(node))
        else:
            edit = QLineEdit()
            if f.type == F.TYPE_BYTES:
                edit.setPlaceholderText("HEX")
                edit.setText(value.hex(" ") if value is not None else "")
            elif value is not None:
                edit.setText(str(value))
            else:
                edit.setPlaceholderText(str(f.default_value))
            edit.textChanged.connect(lambda *_: self.check(node))
        self.tree.setItemWidget(node, 2, edit)
        return node

    def expand(self, node):
        if not node.container and node.field.message_type and not node.childCount():
            try:
                self.populate(node, node.field.message_type, None, node.depth + 1)
            except ValueError as exc:
                self.status.setText(str(exc))

    def check(self, node):
        while node:
            if not node.container:
                node.setCheckState(0, Qt.Checked)
            node = node.parent()

    def changed(self, node, col):
        if col or not hasattr(node, "field") or node.container or node.checkState(0) != Qt.Checked:
            return
        self.check(node.parent())
        group = node.field.containing_oneof
        if group:
            parent = node.parent() or self.tree.invisibleRootItem()
            for i in range(parent.childCount()):
                sibling = parent.child(i)
                if sibling is not node and sibling.field.containing_oneof == group:
                    sibling.setCheckState(0, Qt.Unchecked)

    def add(self):
        item = self.tree.currentItem()
        while item and not item.container:
            item = item.parent()
        if item:
            try:
                child = self.node(item, item.field, item.depth, None)
                self.check(child)
                item.setExpanded(True)
                child.setExpanded(True)
                self.tree.setCurrentItem(child)
            except ValueError as exc:
                self.status.setText(str(exc))

    def remove(self):
        item = self.tree.currentItem()
        if item and item.parent() and item.parent().container:
            group = item.parent()
            group.removeChild(item)
            for i in range(group.childCount()):
                group.child(i).setText(0, f"[{i}]")

    def as_text(self, parent):
        parts = []
        for i in range(parent.childCount()):
            node = parent.child(i)
            if node.container:
                parts.append(self.as_text(node))
                continue
            if node.checkState(0) != Qt.Checked:
                continue
            f = node.field
            if f.message_type:
                parts.append(f.name + " { " + self.as_text(node) + " }")
                continue
            edit = self.tree.itemWidget(node, 2)
            val = edit.currentText() if isinstance(edit, QComboBox) else edit.text()
            if f.type == F.TYPE_STRING:
                val = json.dumps(val, ensure_ascii=False)
            elif f.type == F.TYPE_BYTES:
                val = '"' + "".join(f"\\x{b:02x}" for b in bytes.fromhex(val)) + '"'
            else:
                val = val.strip() or str(f.default_value)
            # Prevent numeric input from introducing extra TextFormat fields.
            if not f.enum_type and f.type not in (F.TYPE_STRING, F.TYPE_BYTES, F.TYPE_BOOL):
                if any(c not in "0123456789eE+-.xXabcdefABCDEF" for c in val):
                    raise ValueError(f"Invalid value for {f.name}")
            parts.append(f.name + ": " + val)
        return "\n".join(parts)

    def apply(self):
        try:
            if self.truncated:
                raise ValueError("Too many fields")
            msg = text_format.Parse(self.as_text(self.tree.invisibleRootItem()), self.cls())
            if not msg.IsInitialized():
                raise ValueError(str(msg.FindInitializationErrors()))
        except (ValueError, text_format.ParseError) as exc:
            self.status.setText(str(exc))
            return
        self.page.message.setText(self.types.currentText())
        self.page.text.setPlainText(text_format.MessageToString(msg, as_utf8=True))
        self.accept()
