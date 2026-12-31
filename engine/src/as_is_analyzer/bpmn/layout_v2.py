"""Layered horizontal BPMN DI layout. Only sequence flows determine ranks."""
from collections import defaultdict
from dataclasses import dataclass
from heapq import heappop, heappush

from as_is_analyzer.models.process_v2 import ProcessModelV2


@dataclass(frozen=True)
class Box:
    x: int
    y: int
    w: int
    h: int

    @property
    def cx(self):
        return self.x + self.w // 2

    @property
    def cy(self):
        return self.y + self.h // 2


def _ranks(nodes, flows):
    successors = defaultdict(list)
    degree = dict.fromkeys(nodes, 0)
    for edge in flows:
        successors[edge.source_id].append(edge.target_id)
        degree[edge.target_id] += 1
    ready = []
    rank = dict.fromkeys(nodes, 0)
    for key, count in degree.items():
        if not count:
            heappush(ready, key)
    while degree:
        if not ready:
            # Break a cycle at an already reached node, retaining the returning edge.
            reached = (k for k in degree if rank[k])
            heappush(ready, min(reached, key=lambda k: (rank[k], k)))
        key = heappop(ready)
        del degree[key]
        for target in successors[key]:
            if target in degree:
                rank[target] = max(rank[target], rank[key] + 1)
                degree[target] -= 1
                if not degree[target]:
                    heappush(ready, target)
    return rank


def _layout_scope(graph, config, embedded):
    if config.get("orientation") != "horizontal":
        raise ValueError("Only horizontal pools are supported")
    pool, sizes = config["participant"], config["nodes"]
    left, top = int(pool["x"]), int(pool["y"])
    width, height, event = (int(sizes[k]) for k in ("task_width", "task_height", "event_size"))
    if min(width, height, event) <= 0:
        raise ValueError("Invalid template dimensions")
    cell = max(width, event, 50)
    pitch = max(int(sizes["gap"]), cell + 100)
    row = max(int(pool["lane_height"]), max(height, event, 50) + 100)
    margin = max(80, int(sizes["horizontal_margin"]))
    if embedded:
        row = max(row, max(b.h for b, _, _ in embedded.values()) + 100)
    extra_top = 130 if graph.data_references else 0
    extra_bottom = 100 if graph.annotations else 0
    nodes = {n.id: n for n in graph.nodes}
    ranks = _ranks(nodes, graph.sequence_flows)
    # Align the first message start in a receiving pool with its sender.
    # Shifting a whole pool leaves its sequence ranks unchanged relative to one another.
    offset = {n.participant_id: 0 for n in nodes.values() if n.type == "start"}
    triggers = sorted((edge for edge in graph.message_flows
                       if nodes[edge.target_id].type == "messageStart"), key=lambda e: e.id)
    while len(offset) < len(graph.participants):
        before = len(offset)
        for edge in triggers:
            sender = nodes[edge.source_id].participant_id
            receiver = nodes[edge.target_id].participant_id
            if sender in offset and receiver not in offset:
                offset[receiver] = offset[sender] + ranks[edge.source_id]
        if len(offset) == before:
            raise ValueError("Missing message trigger for pool")
    for key in nodes:
        ranks[key] += offset[nodes[key].participant_id]
    columns = defaultdict(lambda: defaultdict(list))
    for key in sorted(nodes):
        columns[nodes[key].participant_id][ranks[key]].append(key)
    boxes, paths = {}, {}
    outer = defaultdict(list)
    for edge in graph.sequence_flows:
        if ranks[edge.target_id] != ranks[edge.source_id] + 1:
            outer[nodes[edge.source_id].participant_id].append(edge.id)
    widths = defaultdict(lambda: cell)
    for key, (bounds, _, _) in embedded.items():
        widths[ranks[key]] = max(widths[ranks[key]], bounds.w)
    centers = {}
    cursor = left + margin
    for col in range(max(ranks.values()) + 1):
        centers[col] = cursor + widths[col] // 2
        cursor += widths[col] + pitch - cell
    pool_width = max(cursor - left + margin - (pitch - cell),
                     2 * margin + 160 * len(graph.data_references),
                     2 * margin + 220 * len(graph.annotations))
    tracks = {}
    for participant in graph.participants:
        key = participant.id
        for i, flow_id in enumerate(sorted(outer[key])):
            tracks[flow_id] = top + 42 + 38 * i
        padding = len(outer[key]) * 38 + extra_top
        rows = max(map(len, columns[key].values()))
        boxes[key] = Box(left, top, pool_width, rows * row + padding + extra_bottom)
        for col, group in columns[key].items():
            for i, node_id in enumerate(group):
                kind = nodes[node_id].type
                w, h = width, height
                if kind in {"start", "messageStart", "end"}:
                    w = h = event
                elif kind.endswith("Gateway"):
                    w = h = 50
                if node_id in embedded:
                    bounds = embedded[node_id][0]
                    w, h = bounds.w, bounds.h
                cx = centers[col]
                cy = top + padding + row // 2 + i * row
                boxes[node_id] = Box(cx - w // 2, cy - h // 2, w, h)
        top += rows * row + padding + extra_bottom + 90

    for edge in graph.sequence_flows:
        a, b = boxes[edge.source_id], boxes[edge.target_id]
        start, end = (a.x + a.w, a.cy), (b.x, b.cy)
        if edge.id in tracks:
            y = tracks[edge.id]
            x1, x2 = a.cx + widths[ranks[edge.source_id]] // 2 + 24, b.cx - widths[ranks[edge.target_id]] // 2 - 24
            points = [start, (x1, a.cy), (x1, y), (x2, y), (x2, b.cy), end]
        elif a.cy == b.cy:
            points = [start, end]
        else:
            mid = a.cx + widths[ranks[edge.source_id]] // 2 + (pitch - cell) // 2
            if nodes[edge.source_id].type.endswith("Gateway"):
                start = (a.cx, a.y + a.h if a.cy < b.cy else a.y)
                points = [start, (a.cx, b.cy), end]
                if any(box.cx == a.cx and min(a.cy, b.cy) <= box.cy <= max(a.cy, b.cy)
                       for key, box in boxes.items() if key in nodes and key != edge.source_id):
                    points = [(a.x + a.w, a.cy), (mid, a.cy), (mid, b.cy), end]
            elif nodes[edge.target_id].type.endswith("Gateway") and a.cy > b.cy and not any(
                box.cx == b.cx and b.cy < box.cy <= a.cy for key, box in boxes.items() if key in nodes
            ):
                points = [start, (b.cx, a.cy), (b.cx, b.y + b.h)]
            else:
                points = [start, (mid, a.cy), (mid, b.cy), end]
        paths[edge.id] = points

    ports = defaultdict(list)
    for edge in graph.message_flows:
        for key, other in ((edge.source_id, edge.target_id), (edge.target_id, edge.source_id)):
            ports[key, boxes[key].cy < boxes[other].cy].append(edge.id)

    def port_x(key, below, flow_id):
        group = ports[key, below]
        box = boxes[key]
        if nodes[key].type in {"messageStart", "end"} or len(group) == 1:
            return box.cx
        return box.x + (group.index(flow_id) + 1) * box.w // (len(group) + 1)

    for edge in graph.message_flows:
        a, b = boxes[edge.source_id], boxes[edge.target_id]
        direction = 1 if a.cy < b.cy else -1
        sx = port_x(edge.source_id, direction > 0, edge.id)
        tx = port_x(edge.target_id, direction < 0, edge.id)
        start = (sx, a.y + a.h if direction > 0 else a.y)
        end = (tx, b.y if direction > 0 else b.y + b.h)
        y1 = a.cy + direction * (row // 2 - 16)
        y2 = b.cy - direction * (row // 2 - 16)
        x = a.cx + widths[ranks[edge.source_id]] // 2 + 38
        if abs(a.cy - b.cy) == row + 90:
            mid = (a.cy + b.cy) // 2
            paths[edge.id] = [start, end] if sx == tx else [start, (sx, mid), (tx, mid), end]
        elif sx == tx and not any(
            k in nodes and box.cx == a.cx and min(a.cy, b.cy) < box.cy < max(a.cy, b.cy)
            for k, box in boxes.items()
        ):
            paths[edge.id] = [start, end]
        else:
            paths[edge.id] = [start, (sx, y1), (x, y1), (x, y2), (tx, y2), end]
    return boxes, paths


def _spread(items, bounds, gap):
    """Keep external labels apart while staying close to the activity."""
    items = sorted(items)
    # Reserve symmetric space for adjacent labels sharing a task.
    last = bounds.x + 32 - gap // 2
    for index, (preferred, key) in enumerate(items):
        limit = bounds.x + bounds.w - gap // 2 - 12 - gap * (len(items) - index - 1)
        if len(items) > 1:
            preferred = min(preferred, (preferred + items[-1][0] - gap * (len(items)-1-index)) // 2)
        last = min(limit, max(last + gap, preferred))
        yield key, last


def _decorate(graph, boxes, paths):
    nodes = {n.id: n for n in graph.nodes}
    data = {d.id: d for d in graph.data_references}
    links = defaultdict(list)
    notes = defaultdict(list)
    for link in graph.data_links:
        links[link.data_id].append(link)
    for note in graph.annotations:
        notes[nodes[note.node_id].participant_id].append(note)
    for pool in graph.participants:
        frame = boxes[pool.id]
        targets = []
        for key, group in links.items():
            if nodes[group[0].activity_id].participant_id == pool.id:
                targets.append((sum(boxes[a.activity_id].cx for a in group) // len(group), key))
        for key, cx in _spread(targets, frame, 160):
            w, h = (50, 50) if data[key].type == "dataStore" else (36, 50)
            item = boxes[key] = Box(cx - w // 2, frame.y + 60, w, h)
            group = sorted(links[key], key=lambda a: boxes[a.activity_id].cx)
            for i, link in enumerate(group):
                activity = boxes[link.activity_id]
                x = activity.cx
                if cx != x:
                    x += (1 if cx > x else -1) * min(26, activity.w // 4)
                port = item.x + (i+1) * item.w // (len(group)+1)
                points = [(port, item.y + item.h)]
                if port != x:
                    y = item.y + item.h + 30
                    points.extend([(port, y), (x, y)])
                points.append((x, activity.y))
                paths[link.id] = points if link.direction == "input" else points[::-1]
        by_id = {n.id: n for n in notes[pool.id]}
        anchors = [(boxes[n.node_id].cx, n.id) for n in by_id.values()]
        for key, cx in _spread(anchors, frame, 220):
            anchor = boxes[by_id[key].node_id]
            note = boxes[key] = Box(cx - 100, frame.y + frame.h - 96, 200, 76)
            paths[key] = [(anchor.cx, anchor.y + anchor.h), (cx, note.y)]


def layout_graph(graph: ProcessModelV2, config: dict):
    nodes = {n.id: n for n in graph.nodes}

    def scope(parent):
        links = [a for a in graph.data_links if nodes[a.activity_id].parent_id == parent]
        data = {a.data_id for a in links}
        return graph.model_copy(update={
            "participants": [p for p in graph.participants
                             if not parent or p.id == nodes[parent].participant_id],
            "nodes": [n for n in graph.nodes if n.parent_id == parent],
            "sequence_flows": [e for e in graph.sequence_flows if nodes[e.source_id].parent_id == parent],
            "message_flows": [] if parent else graph.message_flows,
            "data_links": links,
            "data_references": [d for d in graph.data_references if d.id in data],
            "annotations": [a for a in graph.annotations if nodes[a.node_id].parent_id == parent],
        })

    embedded = {}
    for node in graph.nodes:
        if node.type == "subProcess":
            child = scope(node.id)
            boxes, paths = _layout_scope(child, config, {})
            _decorate(child, boxes, paths)
            frame = boxes.pop(node.participant_id)
            embedded[node.id] = (Box(frame.x, frame.y - 32, frame.w, frame.h + 32), boxes, paths)
    main = scope(None)
    boxes, paths = _layout_scope(main, config, embedded)
    _decorate(main, boxes, paths)
    for key, (frame, children, edges) in embedded.items():
        dx, dy = boxes[key].x - frame.x, boxes[key].y - frame.y
        for child, box in children.items():
            boxes[child] = Box(box.x + dx, box.y + dy, box.w, box.h)
        for edge, points in edges.items():
            paths[edge] = [(x + dx, y + dy) for x, y in points]
    return boxes, paths
