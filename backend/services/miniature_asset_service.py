"""Bounded validation of self-contained, uncompressed glTF 2.0 miniatures."""
import io
import json
import struct

from fastapi import HTTPException
from PIL import Image

MAX_GLB_BYTES = 8 * 1024 * 1024
MAX_TRIANGLES = 400_000
MAX_MINIATURES = 25
_HEADER = struct.Struct('<III')
_CHUNK = struct.Struct('<II')
_COMPONENT_BYTES = {5120: 1, 5121: 1, 5122: 2, 5123: 2, 5125: 4, 5126: 4}
_WIDTH = {'SCALAR': 1, 'VEC2': 2, 'VEC3': 3, 'VEC4': 4, 'MAT2': 4, 'MAT3': 9, 'MAT4': 16}


def _require(ok, message='GLB 数据不完整或引用无效'):
    if not ok:
        raise HTTPException(422, message)


def _integer(value, minimum=0):
    _require(type(value) is int and value >= minimum)
    return value


def _at(rows, index):
    _require(_integer(index) < len(rows))
    return rows[index]


def _rows(doc, key, limit=16384):
    rows = doc.get(key, [])
    _require(isinstance(rows, list) and len(rows) <= limit and all(isinstance(r, dict) for r in rows),
             f'模型的 {key} 格式无效或数量过多')
    return rows


def _chunk(data, offset, expected):
    _require(offset + 8 <= len(data))
    size, kind = _CHUNK.unpack_from(data, offset)
    end = offset + 8 + size
    _require(kind == expected and size % 4 == 0 and end <= len(data), 'GLB 分块长度或类型无效')
    return memoryview(data)[offset + 8:end], end


def _check_images(images, views, binary):
    pixels = 0
    for image in images:
        view = _at(views, image.get('bufferView'))
        start = view.get('byteOffset', 0)
        _require(image.get('mimeType') in ('image/png', 'image/jpeg', 'image/webp'))
        try:
            with Image.open(io.BytesIO(binary[start:start + view['byteLength']]), formats=['PNG', 'JPEG', 'WEBP']) as decoded:
                pixels += decoded.width * decoded.height
                _require(pixels <= 16_777_216, '模型内嵌纹理总像素超过上限')
        except (Image.DecompressionBombError, OSError, ValueError, SyntaxError) as exc:
            raise HTTPException(422, '无法读取内嵌纹理') from exc


def _check_buffers(doc, binary):
    buffers = _rows(doc, 'buffers', 1)
    images = _rows(doc, 'images', 32)
    textures = _rows(doc, 'textures', 32)
    _require(all('uri' not in row for row in buffers + images), '只接受资源全部内嵌的 GLB')
    length = _integer(buffers[0].get('byteLength'), 1) if buffers else 0
    _require(0 <= len(binary) - length <= 3)
    views = _rows(doc, 'bufferViews')
    for view in views:
        _require(_integer(view.get('buffer')) == 0)
        _require(_integer(view.get('byteOffset', 0)) + _integer(view.get('byteLength'), 1) <= length)
        _require('EXT_meshopt_compression' not in view.get('extensions', {}))
    _check_images(images, views, binary)
    for texture in textures:
        if 'source' in texture:
            _at(images, texture['source'])

    accessors = _rows(doc, 'accessors')
    total = 0
    for accessor in accessors:
        count = _integer(accessor.get('count'), 1)
        total += count
        _require(total <= 5_000_000, '模型顶点数据量过大')
        component = _integer(accessor.get('componentType'))
        width = _WIDTH.get(accessor.get('type'))
        _require(width and component in _COMPONENT_BYTES)
        # Sparse accessors expand beyond the binary chunk when decoded.
        _require('sparse' not in accessor, '请将稀疏网格转换为普通网格后导出')
        view = _at(views, accessor.get('bufferView'))
        packed = width * _COMPONENT_BYTES[component]
        stride = _integer(view.get('byteStride', packed), packed)
        offset = _integer(accessor.get('byteOffset', 0))
        _require(stride <= 252 and offset + (count - 1) * stride + packed <= view['byteLength'])
    return accessors, views


def _mesh_faces(mesh, accessors, views, binary, index_maxima):
    faces = 0
    for primitive in _rows(mesh, 'primitives', 4096):
        _require('KHR_draco_mesh_compression' not in primitive.get('extensions', {}))
        attributes = primitive.get('attributes')
        _require(isinstance(attributes, dict) and 'POSITION' in attributes)
        position = _at(accessors, attributes['POSITION'])
        _require(position['type'] == 'VEC3')
        for index in attributes.values():
            _require(_at(accessors, index)['count'] == position['count'])
        count = position['count']
        if 'indices' in primitive:
            indices = _at(accessors, primitive['indices'])
            _require(indices['type'] == 'SCALAR' and indices['componentType'] in (5121, 5123, 5125))
            count = indices['count']
            # Index buffers can be reused by many primitives. Read each once,
            # without trusting the optional max attribute supplied by the file.
            key = primitive['indices']
            if key not in index_maxima:
                view = views[indices['bufferView']]
                _require('byteStride' not in view)
                start = view.get('byteOffset', 0) + indices.get('byteOffset', 0)
                component = indices['componentType']
                size = _COMPONENT_BYTES[component]
                code = {5121: '<B', 5123: '<H', 5125: '<I'}[component]
                values = struct.iter_unpack(code, binary[start:start + size * count])
                index_maxima[key] = max(values)[0]
            _require(index_maxima[key] < position['count'], '模型包含越界的顶点索引')
        mode = _integer(primitive.get('mode', 4))
        _require(mode in (4, 5, 6) and count >= 3 and (mode != 4 or count % 3 == 0),
                 '请导出三角形网格')
        faces += count // 3 if mode == 4 else count - 2
    _require(faces > 0, '模型没有可用的三角形网格')
    return faces


def _instance_faces(doc, meshes):
    # Count repeated mesh references. Reject cycles, deep trees and shared
    # parents before a loader expands the node hierarchy on teammates' devices.
    nodes = _rows(doc, 'nodes', 4096)
    parents = {}
    faces = 0
    for i, node in enumerate(nodes):
        _require('EXT_mesh_gpu_instancing' not in node.get('extensions', {}))
        if 'mesh' in node:
            faces += _at(meshes, node['mesh'])
        children = node.get('children', [])
        _require(isinstance(children, list))
        for child in children:
            _at(nodes, child)
            _require(child not in parents)
            parents[child] = i
    for i in parents:
        depth = 0
        while i in parents:
            depth += 1
            _require(depth <= 128, '模型节点嵌套过深或存在循环')
            i = parents[i]
    scenes = _rows(doc, 'scenes', 64)
    active = _at(scenes, doc.get('scene', 0))
    for scene in scenes:
        roots = scene.get('nodes', [])
        _require(isinstance(roots, list) and len(roots) <= len(nodes))
        for root in roots:
            _at(nodes, root)
            _require(root not in parents)
        _require(len(set(roots)) == len(roots))
    stack = list(active.get('nodes', []))
    while stack:
        node = nodes[stack.pop()]
        if 'mesh' in node:
            return faces
        stack.extend(node.get('children', []))
    raise HTTPException(422, '模型的默认场景内没有网格')


def validate_glb_bytes(data: bytes) -> int:
    if len(data) > MAX_GLB_BYTES:
        raise HTTPException(413, '模型不能超过 8 MB')
    _require(len(data) >= 24 and _HEADER.unpack_from(data) == (0x46546C67, 2, len(data)),
             '请选择完整的 GLB 2.0 文件')
    raw, end = _chunk(data, 12, 0x4E4F534A)
    binary = b''
    if end < len(data):
        binary, end = _chunk(data, end, 0x004E4942)
        _require(end == len(data))
    try:
        doc = json.loads(bytes(raw).decode('utf-8'), parse_constant=lambda _: _require(False))
        _require(isinstance(doc, dict) and isinstance(doc.get('asset'), dict) and doc['asset'].get('version') == '2.0')
        for field in ('extensionsRequired', 'extensionsUsed'):
            extensions = doc.get(field, [])
            _require(isinstance(extensions, list) and all(isinstance(s, str) for s in extensions))
            _require(not any(key in s.lower() for s in extensions for key in ('draco', 'meshopt', 'basisu')),
                     '请导出未压缩的 GLB 模型')
        accessors, views = _check_buffers(doc, binary)
        index_maxima = {}
        meshes = [_mesh_faces(mesh, accessors, views, binary, index_maxima) for mesh in _rows(doc, 'meshes', 4096)]
        count = _instance_faces(doc, meshes)
        _require(1 <= count <= MAX_TRIANGLES and sum(meshes) <= MAX_TRIANGLES,
                 '请选择含 1 至 40 万个三角面的棋子')
        return count
    except (TypeError, ValueError, RecursionError, OverflowError) as exc:
        raise HTTPException(422, 'GLB 模型描述无效') from exc
