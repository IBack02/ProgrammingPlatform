"""Validate starter records. Needs jsonschema (local install supported below)."""
from pathlib import Path
import csv
import json
import sys
from datetime import datetime

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / '.tools' / 'validation'))
try:
    from jsonschema import Draft202012Validator, FormatChecker
except ImportError:
    raise SystemExit('Install locally: python -m pip install --target .tools/validation jsonschema')


def read(relative):
    return json.loads((ROOT / relative).read_text(encoding='utf-8'))


def signed_area(ring):
    ox, oy = ring[0]
    return sum((p[0] - ox) * (q[1] - oy) - (q[0] - ox) * (p[1] - oy)
               for p, q in zip(ring, ring[1:])) / 2


def check_buildings(relative, validator):
    records = read(relative)
    seen = set()
    for record in records:
        validator.validate(record)
        key = record['building_id']
        assert key not in seen, f'Duplicate building ID: {key}'
        seen.add(key)
        sources = {item['source_id'] for item in record['sources']}
        assert len(sources) == len(record['sources']), 'Duplicate source ID'
        assert set(record['geometry_source_ids']) <= sources, 'Missing geometry source'
        for field, value in record['dimensions'].items():
            if value is not None:
                evidence = record['dimension_evidence'].get(field)
                assert evidence, f'Missing evidence: {key}/{field}'
                assert set(evidence['source_ids']) <= sources, 'Missing dimension source'
                if evidence['quality'] in ('documented', 'measured'):
                    assert evidence['source_ids'], 'Non-synthetic measurement needs source'
        geometry = record['footprint']
        if geometry:
            polygons = [geometry['coordinates']] if geometry['type'] == 'Polygon' else geometry['coordinates']
            for rings in polygons:
                for index, ring in enumerate(rings):
                    assert ring[0] == ring[-1], f'Open ring: {key}'
                    area = signed_area(ring)
                    assert area > 0 if index == 0 else area < 0, f'Wrong winding: {key}'
        if record['model']:
            # Web deployment paths are checked against prepared source assets.
            asset_name = Path(record['model']['asset_path']).name
            manifest_name = Path(record['model']['manifest_path']).name
            pairs = [(ROOT / 'models' / folder / asset_name, ROOT / 'models' / folder / manifest_name)
                     for folder in ('examples', 'buildings')]
            matched = [(asset, manifest) for asset, manifest in pairs if asset.is_file() and manifest.is_file()]
            assert len(matched) == 1, f'Missing or ambiguous asset: {key}'
            asset_manifest = json.loads(matched[0][1].read_text(encoding='utf-8'))
            assert asset_manifest['building_id'] in (None, key), f'Model ID mismatch: {key}'
    print(f'{relative}: {len(records)} valid records')
    return seen


building_schema = read('schemas/building.schema.json')
resource_schema = read('schemas/resource.schema.json')
for schema in (building_schema, resource_schema):
    Draft202012Validator.check_schema(schema)
building_validator = Draft202012Validator(building_schema, format_checker=FormatChecker())
resource_validator = Draft202012Validator(resource_schema, format_checker=FormatChecker())
demo_ids = check_buildings('data/examples/buildings.json', building_validator)
check_buildings('data/verified/buildings.json', building_validator)

resources = read('data/examples/resources.json')
seen_keys = set()
intervals = {}
for record in resources:
    resource_validator.validate(record)
    assert record['building_id'] in demo_ids, 'Unknown building ID'
    start = datetime.fromisoformat(record['period_start'])
    end = datetime.fromisoformat(record['period_end'])
    assert start.tzinfo and end.tzinfo and start < end, 'Invalid period'
    key = (record['building_id'], record['metric'], start, end)
    assert key not in seen_keys, 'Duplicate resource record'
    seen_keys.add(key)
    group = key[:2]
    for old_start, old_end in intervals.get(group, []):
        assert not (start < old_end and old_start < end), 'Overlapping intervals'
    intervals.setdefault(group, []).append((start, end))

with (ROOT / 'data/examples/resources.csv').open(encoding='utf-8', newline='') as stream:
    csv_records = list(csv.DictReader(stream))
for record in csv_records:
    record['schema_version'] = '1.0'
    record['value'] = float(record['value']) if record['value'] else None
    resource_validator.validate(record)
assert csv_records == resources, 'CSV and JSON do not match'

for filename in ('house', 'apartment-5f', 'house-hip', 'apartment-9f-l', 'commercial-hall'):
    manifest = read(f'models/examples/{filename}.manifest.json')
    assert manifest['units'] == 'm' and manifest['basis'] == 'east-up-south'
    assert manifest['geometry_quality'] == 'synthetic' and manifest['building_id'] is None
    assert manifest['triangle_count'] > 0

print(f'resources: {len(resources)} records; CSV/JSON match; IDs, units, intervals checked')
print('Schemas valid. Ring closure/winding checked; complete GIS topology and in-app placement still require integration checks.')
