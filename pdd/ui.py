"""Разбор XML от `uiautomator dump` в дерево узлов."""
import re
import xml.etree.ElementTree as ET

_BOUNDS = re.compile(r"\[(-?\d+),(-?\d+)\]\[(-?\d+),(-?\d+)\]")


class Node:
    __slots__ = ("text", "desc", "rid", "cls", "pkg", "bounds", "clickable", "children", "parent")

    def __init__(self, attrs, parent=None):
        self.text = (attrs.get("text") or "").strip()
        self.desc = (attrs.get("content-desc") or "").strip()
        self.rid = attrs.get("resource-id") or ""
        self.cls = attrs.get("class") or ""
        self.pkg = attrs.get("package") or ""
        m = _BOUNDS.search(attrs.get("bounds") or "")
        self.bounds = tuple(int(v) for v in m.groups()) if m else (0, 0, 0, 0)
        self.clickable = attrs.get("clickable") == "true"
        self.children = []
        self.parent = parent

    @property
    def label(self):
        return self.text or self.desc

    @property
    def center(self):
        x1, y1, x2, y2 = self.bounds
        return (x1 + x2) // 2, (y1 + y2) // 2

    @property
    def area(self):
        x1, y1, x2, y2 = self.bounds
        return max(0, x2 - x1) * max(0, y2 - y1)

    def walk(self):
        yield self
        for c in self.children:
            yield from c.walk()

    def texts(self):
        """Все непустые подписи поддерева в порядке обхода (сверху вниз, слева направо)."""
        out = []
        for n in self.walk():
            lab = n.text or n.desc
            # PDD кладёт полное название в content-desc, а в text — обрезанное
            if n.text and n.desc and len(n.desc) > len(n.text) and n.desc.startswith(n.text[:4]):
                lab = n.desc
            if lab and (not out or out[-1] != lab):
                out.append(lab)
        return out

    def __repr__(self):
        return f"<Node {self.label[:20]!r} {self.bounds}>"


def parse(xml_text):
    """Вернуть плоский список всех узлов (первый — корень)."""
    root_el = ET.fromstring(xml_text)
    nodes = []

    def rec(el, parent):
        n = Node(el.attrib, parent)
        nodes.append(n)
        if parent:
            parent.children.append(n)
        for ch in el:
            if ch.tag == "node":
                rec(ch, n)

    root = Node({}, None)
    nodes.append(root)
    for ch in root_el:
        if ch.tag == "node":
            rec(ch, root)
    return nodes


def find_text(nodes, text, exact=False):
    """Найти видимый узел с подписью; если он сам не кликабелен — подняться к кликабельному родителю."""
    best = None
    for n in nodes:
        lab = n.label
        if not lab or n.area == 0:
            continue
        if (lab == text) if exact else (text in lab):
            if best is None or (lab == text and best.label != text):
                best = n
    if best is None:
        return None
    p = best
    while p is not None and not p.clickable:
        p = p.parent
    return p if (p is not None and p.area > 0 and p.area < best.area * 40) else best


def clickable_labels(nodes):
    """Список (подпись, центр) кликабельных элементов — для исследования экранов."""
    out = []
    for n in nodes:
        if n.clickable and n.area > 0:
            t = [x for x in n.texts() if x][:3]
            if t:
                out.append((" | ".join(t), n.center))
    return out


def screen_package(nodes):
    """Пакет приложения, которому принадлежит экран (по самому большому узлу)."""
    best = max((n for n in nodes if n.pkg), key=lambda n: n.area, default=None)
    return best.pkg if best else ""
