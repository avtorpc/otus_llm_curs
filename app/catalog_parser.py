import csv
import re
from collections import Counter, defaultdict
from collections.abc import Iterator
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from pathlib import Path


PRODUCT_FIELDS = {
    "type_of_product": "Тип изделия",
    "collection": "Коллекция",
    "type_of_wood": "Древесина",
    "construction": "Конструкция",
    "design": "Дизайн",
    "selection": "Селекция",
    "type_of_serface": "Тип поверхности",
    "type_of_coating": "Вид покрытия",
    "picture": "Рисунок",
    "color": "Цвет",
    "materialo": "Ссылка на визуализацию",
    "materialo_3d": "ФактураЗД",
}
TRANSLITERATION = str.maketrans(dict(zip(
    "абвгдеёжзийклмнопрстуфхцчшщъыьэюя",
    ("a", "b", "v", "g", "d", "e", "yo", "zh", "z", "i", "y", "k", "l", "m",
     "n", "o", "p", "r", "s", "t", "u", "f", "kh", "ts", "ch", "sh", "shch",
     "", "y", "", "e", "yu", "ya"),
)))


@dataclass
class CatalogNode:
    razdel_id: str
    razdel_name: str
    razdel_parent: str | None
    type: str
    active: bool = True
    img_url: str = '["default.png"]'
    title: str | None = None
    description: str | None = None
    keywords: str | None = None
    art: str | None = None
    materialo: str | None = None
    materialo_3d: str | None = None
    price: Decimal | None = None
    strike_price: Decimal | None = None
    type_of_product: str | None = None
    collection: str | None = None
    type_of_wood: str | None = None
    construction: str | None = None
    design: str | None = None
    selection: str | None = None
    width_metric: str | None = None
    length_metric: str | None = None
    type_of_serface: str | None = None
    type_of_coating: str | None = None
    picture: str | None = None
    color: str | None = None
    rate: int = 1
    url_name: str | None = None
    real_tovar: bool | None = None


@dataclass
class ImageBindings:
    images: dict[str, list[str]]
    missing: int
    with_placeholder: int
    unknown_targets: int


class CatalogParser:
    default_image = "default.png"

    def __init__(self, data_dir: Path):
        self.csv_dir = data_dir / "catalog_csv"
        self.image_dir = (data_dir / "prod").resolve()

    def _rows(self, number: int, columns: tuple[str, ...]) -> Iterator[tuple[int, dict]]:
        name = f"table_{number}.csv"
        with (self.csv_dir / name).open(encoding="utf-8-sig", newline="") as handle:
            reader = csv.DictReader(handle, strict=True)
            headers = reader.fieldnames or []
            missing = set(columns) - set(headers)
            if missing or len(headers) != len(set(headers)):
                raise ValueError(f"{name}: отсутствуют или повторяются заголовки: {', '.join(sorted(missing))}")
            for row in reader:
                if None in row or None in row.values():
                    raise ValueError(f"{name}, строка {reader.line_num}: неверное число полей")
                yield reader.line_num, {key: value.strip() for key, value in row.items()}

    @staticmethod
    def _metadata(row):
        return {key.lower(): row[key] or None for key in ("TITLE", "DESCRIPTION", "KEYWORDS")}

    @staticmethod
    def _price(value: str, line: int, column: str) -> Decimal | None:
        if not value:
            return None
        try:
            price = Decimal("".join(value.split()).replace(",", "."))
            if price.is_finite():
                return price
        except InvalidOperation:
            pass
        raise ValueError(f"table_3.csv, строка {line}: некорректное поле «{column}»")

    def read_tree(self, kind: str) -> list[CatalogNode]:
        metadata = ("TITLE", "DESCRIPTION", "KEYWORDS")
        if kind == "t":
            columns = ("Код по прайсу / Артикул", "Код товара", "Цена", "Зачеркнутая цена",
                       "Ширина", "Длина", *PRODUCT_FIELDS.values(), *metadata)
            return [self._item(row, line) for line, row in self._rows(3, columns)]

        number, id_col, name_col, parent_col = {
            "r": (1, "Код раздела", "Название раздела", "Код родителя"),
            "p": (2, "Код товара", "Название товара", "Код раздела"),
        }[kind]
        columns = (id_col, name_col, parent_col, *metadata)
        nodes = []
        for line, row in self._rows(number, columns):
            if not row[id_col] or not row[name_col]:
                raise ValueError(f"table_{number}.csv, строка {line}: пустой код или название")
            has_items = row.get("ЕстьТовары", "").lower()
            if has_items not in ("", "true", "false", "1", "0"):
                raise ValueError(f"table_{number}.csv, строка {line}: неверный признак «ЕстьТовары»")
            nodes.append(CatalogNode(row[id_col], row[name_col], row[parent_col] or None, kind,
                                     real_tovar=has_items not in ("false", "0"), **self._metadata(row)))
        return nodes

    def _item(self, row, line):
        article = row["Код по прайсу / Артикул"]
        if not article:
            raise ValueError(f"table_3.csv, строка {line}: пустой артикул")
        return CatalogNode(
            article, " ".join(filter(None, (row["Тип изделия"], row["Дизайн"]))) or article,
            row["Код товара"] or None, "t", art=article,
            price=self._price(row["Цена"], line, "Цена"),
            strike_price=self._price(row["Зачеркнутая цена"], line, "Зачеркнутая цена"),
            width_metric="".join(row["Ширина"].split()) or None,
            length_metric="".join(row["Длина"].split()) or None,
            **self._metadata(row),
            **{field: row[header] or None for field, header in PRODUCT_FIELDS.items()},
        )

    @staticmethod
    def validate_tree(groups: dict[str, list[CatalogNode]]) -> tuple[dict[str, int], int]:
        all_nodes = [node for group in groups.values() for node in group]
        if any(not groups[kind] for kind in ("r", "p", "t")):
            raise ValueError("Одно из деревьев r, p или t пустое")
        nodes = {node.razdel_id: node for node in all_nodes}
        if len(nodes) != len(all_nodes):
            duplicates = [key for key, count in Counter(node.razdel_id for node in all_nodes).items()
                          if count > 1]
            raise ValueError(f"Повторяющиеся идентификаторы: {', '.join(duplicates[:10])}")

        def section_url(node, ancestors):
            if node.razdel_id in ancestors:
                raise ValueError(f"Цикл разделов у позиции {node.razdel_id}")
            if node.url_name:
                return node.url_name
            slug = re.sub(r"[^a-z0-9]+", "-", node.razdel_name.lower().translate(TRANSLITERATION)).strip("-")
            slug = slug or node.razdel_id
            if node.razdel_parent:
                parent = nodes.get(node.razdel_parent)
                if not parent or parent.type != "r":
                    raise ValueError(f"Не найден родительский раздел для {node.razdel_id}")
                prefix = section_url(parent, ancestors | {node.razdel_id})
                slug = f"{prefix}/{slug}"
            node.url_name = slug
            return slug

        for node in groups["r"] + groups["p"]:
            if node.type == "p" and not node.razdel_parent:
                raise ValueError(f"У предложения {node.razdel_id} отсутствует раздел")
            section_url(node, set())
        item_counts = dict.fromkeys((node.razdel_id for node in groups["p"]), 0)
        unlinked = 0
        for item in groups["t"]:
            if item.razdel_parent not in item_counts:
                unlinked += 1
                continue
            item_counts[item.razdel_parent] += 1
            item.url_name = f"{nodes[item.razdel_parent].url_name}/{item.razdel_id}"
        return item_counts, unlinked

    def _image_exists(self, filename: str) -> bool:
        if not filename or Path(filename).name != filename or "\\" in filename or "\0" in filename:
            return False
        candidate = self.image_dir / filename
        return candidate.is_file() and candidate.resolve().parent == self.image_dir

    def section_image(self, node: CatalogNode) -> str:
        name = f"img_{node.razdel_id}.jpg"
        return name if self._image_exists(name) else self.default_image

    def bind_images(self, kind: str, targets: set[str]) -> ImageBindings:
        if not self._image_exists(self.default_image):
            raise ValueError("Отсутствует обязательная заглушка prod/default.png")
        table, id_col = {"p": (4, "Код товара"), "t": (6, "Артикул")}[kind]
        found = defaultdict(dict)
        missing = unknown = 0
        for _, row in self._rows(table, (id_col, "ИмяФайла")):
            node_id, filename = row[id_col], row["ИмяФайла"]
            if node_id not in targets:
                unknown += 1
            elif self._image_exists(filename):
                found[node_id][filename] = None
            else:
                missing += 1
        images = {key: list(found[key]) if key in found else [self.default_image] for key in targets}
        return ImageBindings(images, missing, len(targets - found.keys()), unknown)
