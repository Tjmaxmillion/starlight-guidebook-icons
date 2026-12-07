import json
import re
import sys
from pathlib import Path
import yaml
from PIL import Image, ImageColor

# Custom YAML loader that tolerates SS14's !type:... tags
class SS14Loader(yaml.SafeLoader):
    pass

def _construct_unknown(loader, tag_suffix, node):
    if isinstance(node, yaml.MappingNode):
        return loader.construct_mapping(node, deep=True)
    if isinstance(node, yaml.SequenceNode):
        return loader.construct_sequence(node, deep=True)
    return loader.construct_scalar(node)

SS14Loader.add_multi_constructor('!', _construct_unknown)

GUIDE_YAMLS = [
    'Resources/Prototypes/_Starlight/Guidebook/sop.yml',
    'Resources/Prototypes/_Starlight/Guidebook/corporatelaw.yml',
]

def find_referenced_entities(repo: Path) -> set[str]:
    xml_paths = set()
    for yml_rel in GUIDE_YAMLS:
        p = repo / yml_rel
        if not p.exists():
            continue
        docs = yaml.load(p.read_text(encoding='utf-8'), Loader=SS14Loader) or []
        for entry in docs:
            if isinstance(entry, dict) and entry.get('type') == 'guideEntry' and entry.get('text'):
                rel = entry['text'].lstrip('/')
                if not rel.startswith('Resources/'):
                    rel = 'Resources/' + rel
                xml_paths.add(repo / rel)

    entities = set()
    for xp in xml_paths:
        if not xp.exists():
            continue
        content = xp.read_text(encoding='utf-8', errors='ignore')
        for m in re.finditer(r'<GuideEntityEmbed[^>]*Entity\s*=\s*["\']([^"\']+)["\']', content, re.I):
            entities.add(m.group(1).strip())
    return entities

def load_all_entities(repo: Path) -> dict[str, dict]:
    entities = {}
    proto_root = repo / 'Resources' / 'Prototypes'
    for yml in proto_root.rglob('*.yml'):
        try:
            data = yaml.load(yml.read_text(encoding='utf-8', errors='ignore'), Loader=SS14Loader)
        except Exception:
            continue
        if not isinstance(data, list):
            continue
        for item in data:
            if isinstance(item, dict) and item.get('type') == 'entity' and isinstance(item.get('id'), str):
                entities[item['id']] = item
    return entities

def resolve_entity(ent_id: str, db: dict[str, dict], seen=None) -> dict:
    if seen is None:
        seen = set()
    if ent_id in seen or ent_id not in db:
        return {'name': None, 'sprite': None, 'state': None, 'color': None, 'layers': []}
    seen.add(ent_id)

    raw = db[ent_id]
    parents = raw.get('parent') or []
    if isinstance(parents, str):
        parents = [parents]

    merged = {'name': None, 'sprite': None, 'state': None, 'color': None, 'layers': []}
    for pid in parents:
        p_res = resolve_entity(pid, db, seen.copy())
        if p_res['name']:
            merged['name'] = p_res['name']
        if p_res['sprite']:
            merged['sprite'] = p_res['sprite']
        if p_res['state']:
            merged['state'] = p_res['state']
        if p_res['color']:
            merged['color'] = p_res['color']
        if p_res['layers']:
            merged['layers'] = [dict(l) for l in p_res['layers']]

    if raw.get('name'):
        merged['name'] = raw['name']

    for comp in (raw.get('components') or []):
        if not isinstance(comp, dict) or comp.get('type') != 'Sprite':
            continue
        if comp.get('sprite'):
            merged['sprite'] = comp['sprite']
        if comp.get('state'):
            merged['state'] = comp['state']
        if comp.get('color'):
            merged['color'] = comp['color']
        if comp.get('layers'):
            for layer in comp['layers']:
                if not isinstance(layer, dict):
                    continue
                l_copy = dict(layer)
                if 'map' in l_copy and merged['layers']:
                    replaced = False
                    for idx, existing in enumerate(merged['layers']):
                        if existing.get('map') == l_copy['map']:
                            merged['layers'][idx] = {**existing, **l_copy}
                            replaced = True
                            break
                    if not replaced:
                        merged['layers'].append(l_copy)
                else:
                    merged['layers'].append(l_copy)

    return merged

def tint_image(img: Image.Image, color_str: str) -> Image.Image:
    try:
        rgba = ImageColor.getcolor(color_str.strip(), 'RGBA')
    except Exception:
        return img
    tr, tg, tb, ta = [c / 255.0 for c in rgba]
    r, g, b, a = img.split()
    r = r.point(lambda v: int(v * tr))
    g = g.point(lambda v: int(v * tg))
    b = b.point(lambda v: int(v * tb))
    a = a.point(lambda v: int(v * ta))
    return Image.merge('RGBA', (r, g, b, a))

def render_entity_icon(resolved: dict, textures_root: Path, scale: int = 2) -> Image.Image | None:
    layers = resolved['layers']
    if not layers and resolved['state']:
        layers = [{'state': resolved['state'], 'sprite': resolved['sprite'], 'color': resolved['color']}]

    canvas = None
    for layer in layers:
        if layer.get('visible') is False:
            continue
        state = layer.get('state')
        sprite_rel = layer.get('sprite') or resolved['sprite']
        if not state or not sprite_rel:
            continue

        rsi_dir = textures_root / sprite_rel.lstrip('/')
        png_path = rsi_dir / f'{state}.png'
        if not png_path.exists():
            continue

        sx, sy = 32, 32
        meta_path = rsi_dir / 'meta.json'
        if meta_path.exists():
            try:
                meta = json.loads(meta_path.read_text(encoding='utf-8'))
                sx = meta.get('size', {}).get('x', 32)
                sy = meta.get('size', {}).get('y', 32)
            except Exception:
                pass

        frame = Image.open(png_path).convert('RGBA').crop((0, 0, sx, sy))
        color = layer.get('color') or resolved.get('color')
        if color:
            frame = tint_image(frame, color)

        if canvas is None:
            canvas = Image.new('RGBA', (sx, sy), (0, 0, 0, 0))
        if frame.size != canvas.size:
            frame = frame.resize(canvas.size, Image.Resampling.NEAREST)
        canvas = Image.alpha_composite(canvas, frame)

    if canvas is None:
        return None
    return canvas.resize((canvas.width * scale, canvas.height * scale), Image.Resampling.NEAREST)

def main():
    if len(sys.argv) < 3:
        print('Usage: python3 extract_starlight_icons.py <repo_path> <out_dir>')
        sys.exit(1)

    repo = Path(sys.argv[1])
    out_dir = Path(sys.argv[2])
    out_dir.mkdir(parents=True, exist_ok=True)
    textures_root = repo / 'Resources' / 'Textures'

    needed = sorted(find_referenced_entities(repo))
    print(f'Found {len(needed)} unique GuideEntityEmbed IDs.')

    db = load_all_entities(repo)
    print(f'Indexed {len(db)} entity prototypes.')

    manifest = {}
    ok = 0
    for ent_id in needed:
        resolved = resolve_entity(ent_id, db)
        img = render_entity_icon(resolved, textures_root, scale=2)
        if img:
            filename = f'{ent_id}.png'
            img.save(out_dir / filename)
            manifest[ent_id] = {'name': resolved.get('name') or ent_id, 'file': filename}
            ok += 1
        else:
            manifest[ent_id] = {'name': resolved.get('name') or ent_id, 'file': None}
            print(f'  [skip] {ent_id} (no sprite resolved)')

    (out_dir / 'manifest.json').write_text(json.dumps(manifest, indent=2), encoding='utf-8')
    print(f'Rendered {ok}/{len(needed)} icons to {out_dir}/')

if __name__ == '__main__':
    main()
