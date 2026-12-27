"""KLayout batch macro. Invoked by route_study with two GDS paths and a report path."""
import json
import os

import pya


def read_layout(key):
    layout = pya.Layout()
    layout.read(os.environ[key])
    top = layout.top_cell()
    layers = {}
    for index in layout.layer_indexes():
        layer = layout.get_info(index)
        layers[f"{layer.layer}/{layer.datatype}"] = pya.Region(top.begin_shapes_rec(index)).merged()
    return layout.dbu, layers


dbu, before = read_layout("QLRO_BEFORE")
new_dbu, after = read_layout("QLRO_AFTER")
if dbu != new_dbu or before.keys() != after.keys():
    raise ValueError("Inconsistent database units or layer sets")

changes = {}
for layer, original in before.items():
    delta = original ^ after[layer]
    if not delta.is_empty():
        box = delta.bbox()
        changes[layer] = {
            "xor_area_um2": round(delta.area() * dbu**2, 4),
            "bounds_um": [round(n * dbu, 4) for n in (box.left, box.bottom, box.right, box.top)],
        }

with open(os.environ["QLRO_DIFF"], "w", encoding="utf-8") as out:
    json.dump(changes, out, indent=2)
