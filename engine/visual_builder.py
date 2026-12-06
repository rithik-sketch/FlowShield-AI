"""Visual Workflow Builder: graph validation, persistence, and execution compilation."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from config import WORKFLOW_STEPS
from database import DatabaseManager

VALID_STEP_TYPES = {
    "receive_order": "Receive Customer Order",
    "check_inventory": "Check Product Inventory",
    "verify_customer": "Verify Customer Details",
    "reserve_inventory": "Reserve Inventory",
    "generate_invoice": "Generate Invoice",
    "confirm_order": "Confirm Order",
    "escalate_human": "Escalate to Human",
}

REQUIRED_ORDER_INDEX = {step_name: idx for idx, (_, step_name, _) in enumerate(WORKFLOW_STEPS)}


@dataclass
class WorkflowNode:
    """A node in the visual workflow graph."""

    node_id: str
    step_name: str
    label: str
    x: int = 0
    y: int = 0

    def to_dict(self) -> dict[str, Any]:
        return {
            "node_id": self.node_id,
            "step_name": self.step_name,
            "label": self.label,
            "x": self.x,
            "y": self.y,
        }


@dataclass
class WorkflowEdge:
    """Directed connection between two workflow nodes."""

    source: str
    target: str
    condition: str = "ON_SUCCESS"  # ON_SUCCESS | ON_FAILURE

    def to_dict(self) -> dict[str, Any]:
        return {"source": self.source, "target": self.target, "condition": self.condition}


@dataclass
class VisualWorkflowDefinition:
    """Serializable visual workflow graph."""

    name: str
    description: str
    nodes: list[WorkflowNode] = field(default_factory=list)
    edges: list[WorkflowEdge] = field(default_factory=list)


def default_order_visual_workflow() -> VisualWorkflowDefinition:
    """Build the default 6-step order fulfillment visual workflow with failure escalation branch."""
    nodes = [
        WorkflowNode(f"N{idx+1}", step_name, label, x=idx * 170 + 30, y=80)
        for idx, (_, step_name, label) in enumerate(WORKFLOW_STEPS)
    ]
    nodes.append(WorkflowNode("N_ESC", "escalate_human", "Escalate to Human", x=540, y=210))

    edges = [
        WorkflowEdge(f"N{idx+1}", f"N{idx+2}", "ON_SUCCESS")
        for idx in range(len(WORKFLOW_STEPS) - 1)
    ]
    edges.append(WorkflowEdge("N4", "N_ESC", "ON_FAILURE"))
    return VisualWorkflowDefinition(
        name="Standard Order Processing",
        description="6-step order fulfillment pipeline with failure escalation branch",
        nodes=nodes,
        edges=edges,
    )


def validate_visual_workflow(defn: VisualWorkflowDefinition) -> tuple[bool, list[str]]:
    """Validate graph structure, step dependencies, and branch rules before execution."""
    errors: list[str] = []
    if not defn.nodes:
        return False, ["Workflow must contain at least one node."]

    node_map = {n.node_id: n for n in defn.nodes}
    if len(node_map) != len(defn.nodes):
        errors.append("Duplicate node_id detected in workflow definition.")

    for n in defn.nodes:
        if n.step_name not in VALID_STEP_TYPES:
            errors.append(f"Unsupported step type '{n.step_name}' on node '{n.node_id}'.")

    step_names_present = {n.step_name for n in defn.nodes}
    for req in ("receive_order", "check_inventory", "verify_customer", "reserve_inventory", "generate_invoice", "confirm_order"):
        if req not in step_names_present:
            errors.append(f"Missing required workflow step '{req}'.")

    seen_edges: set[tuple[str, str, str]] = set()
    success_adj: dict[str, list[str]] = {n.node_id: [] for n in defn.nodes}
    connected_nodes: set[str] = set()

    for edge in defn.edges:
        if edge.source not in node_map:
            errors.append(f"Edge source '{edge.source}' does not exist.")
            continue
        if edge.target not in node_map:
            errors.append(f"Edge target '{edge.target}' does not exist.")
            continue
        if edge.source == edge.target:
            errors.append(f"Self-loop detected on node '{edge.source}'.")
            continue
        if edge.condition not in ("ON_SUCCESS", "ON_FAILURE"):
            errors.append(f"Invalid edge condition '{edge.condition}' on {edge.source}->{edge.target}.")
            continue
        key = (edge.source, edge.target, edge.condition)
        if key in seen_edges:
            errors.append(f"Duplicate edge {edge.source}->{edge.target} ({edge.condition}).")
            continue
        seen_edges.add(key)
        connected_nodes.add(edge.source)
        connected_nodes.add(edge.target)

        if edge.condition == "ON_SUCCESS":
            src_step = node_map[edge.source].step_name
            tgt_step = node_map[edge.target].step_name
            if tgt_step == "escalate_human":
                errors.append("Escalate node can only be targeted via ON_FAILURE branch.")
            elif src_step in REQUIRED_ORDER_INDEX and tgt_step in REQUIRED_ORDER_INDEX:
                if REQUIRED_ORDER_INDEX[src_step] >= REQUIRED_ORDER_INDEX[tgt_step]:
                    errors.append(
                        f"Invalid execution order: '{src_step}' cannot transition ON_SUCCESS to '{tgt_step}'."
                    )
            success_adj[edge.source].append(edge.target)

    if len(defn.nodes) > 1:
        orphans = [n.node_id for n in defn.nodes if n.node_id not in connected_nodes]
        if orphans:
            errors.append(f"Disconnected node(s): {', '.join(orphans)}.")

    # Cycle detection on ON_SUCCESS edges
    visiting: set[str] = set()
    visited: set[str] = set()

    def _has_cycle(nid: str) -> bool:
        if nid in visiting:
            return True
        if nid in visited:
            return False
        visiting.add(nid)
        for nxt in success_adj.get(nid, []):
            if _has_cycle(nxt):
                return True
        visiting.remove(nid)
        visited.add(nid)
        return False

    for nid in node_map:
        if _has_cycle(nid):
            errors.append("Cycle detected in ON_SUCCESS workflow path.")
            break

    return len(errors) == 0, errors


def compile_execution_order(defn: VisualWorkflowDefinition) -> list[str]:
    """Validate and return the ordered list of business step names for WorkflowEngine."""
    ok, errors = validate_visual_workflow(defn)
    if not ok:
        raise ValueError("Invalid visual workflow: " + "; ".join(errors))

    node_map = {n.node_id: n for n in defn.nodes}
    ordered_nodes = sorted(
        [n for n in defn.nodes if n.step_name in REQUIRED_ORDER_INDEX],
        key=lambda n: REQUIRED_ORDER_INDEX[n.step_name],
    )
    return [n.step_name for n in ordered_nodes]


def render_visual_svg(
    defn: VisualWorkflowDefinition,
    step_statuses: dict[str, str] | None = None,
) -> str:
    """Render a clean dark-navy SVG graph showing nodes, branches, and live execution status."""
    status_colors = {
        "SUCCESS": ("#10b981", "#064e3b"),
        "RECOVERED": ("#22d3ee", "#083344"),
        "FAILED": ("#ef4444", "#450a0a"),
        "PENDING": ("#38bdf8", "#0f254a"),
    }
    statuses = step_statuses or {}
    node_map = {n.node_id: n for n in defn.nodes}
    width = max([n.x + 170 for n in defn.nodes] + [900])
    height = max([n.y + 90 for n in defn.nodes] + [280])

    parts = [
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {width} {height}" width="100%" height="{height}">',
        f'<rect width="{width}" height="{height}" rx="10" fill="#071124" stroke="#1e3a8a" stroke-width="1"/>',
    ]

    for edge in defn.edges:
        src = node_map.get(edge.source)
        tgt = node_map.get(edge.target)
        if not src or not tgt:
            continue
        x1, y1 = src.x + 70, src.y + 28
        x2, y2 = tgt.x + 70, tgt.y + 28
        color = "#38bdf8" if edge.condition == "ON_SUCCESS" else "#f59e0b"
        dash = "" if edge.condition == "ON_SUCCESS" else ' stroke-dasharray="5,4"'
        parts.append(
            f'<line x1="{x1}" y1="{y1}" x2="{x2}" y2="{y2}" stroke="{color}" stroke-width="2"{dash}/>'
        )

    for n in defn.nodes:
        st_label = statuses.get(n.step_name, "PENDING")
        stroke, fill = status_colors.get(st_label, ("#38bdf8", "#0f254a"))
        parts.append(
            f'<rect x="{n.x}" y="{n.y}" width="145" height="56" rx="8" fill="{fill}" stroke="{stroke}" stroke-width="1.8"/>'
        )
        parts.append(
            f'<text x="{n.x + 72}" y="{n.y + 24}" text-anchor="middle" font-family="Segoe UI, sans-serif" font-size="11" font-weight="700" fill="#f8fafc">{n.label[:20]}</text>'
        )
        parts.append(
            f'<text x="{n.x + 72}" y="{n.y + 42}" text-anchor="middle" font-family="Segoe UI, sans-serif" font-size="10" fill="{stroke}">{st_label}</text>'
        )

    parts.append("</svg>")
    return "".join(parts)


def apply_node_positions(
    defn: VisualWorkflowDefinition,
    positions_or_json: dict[str, dict[str, int]] | str,
) -> VisualWorkflowDefinition:
    """Apply dragged (x, y) coordinates to nodes in a VisualWorkflowDefinition."""
    import json as _json

    if isinstance(positions_or_json, str):
        positions = _json.loads(positions_or_json)
    else:
        positions = positions_or_json
    if not isinstance(positions, dict):
        raise ValueError("Node positions payload must be a JSON object mapping node_id -> {x, y}.")

    for node in defn.nodes:
        if node.node_id in positions:
            pos = positions[node.node_id]
            node.x = max(0, min(1200, int(pos["x"])))
            node.y = max(0, min(400, int(pos["y"])))
    return defn


def render_draggable_canvas_html(
    defn: VisualWorkflowDefinition,
    step_statuses: dict[str, str] | None = None,
) -> str:
    """Render an interactive HTML5 drag-and-drop workflow canvas with live node status."""
    import json as _json

    statuses = step_statuses or {}
    nodes_js = _json.dumps(
        [
            {
                "id": n.node_id,
                "step": n.step_name,
                "label": n.label,
                "x": n.x,
                "y": n.y,
                "status": statuses.get(n.step_name, "PENDING"),
            }
            for n in defn.nodes
        ]
    )
    edges_js = _json.dumps([e.to_dict() for e in defn.edges])

    return f"""
    <div style="background:#060e20;border:1px solid #1e3a8a;border-radius:10px;padding:8px;font-family:'Segoe UI',sans-serif;">
      <div style="display:flex;justify-content:space-between;align-items:center;margin-bottom:6px;color:#94a3b8;font-size:12px;">
        <span>🖱️ Drag nodes to reposition visually (ON_SUCCESS = cyan, ON_FAILURE = amber dashed)</span>
        <span id="fs-coords" style="color:#38bdf8;"></span>
      </div>
      <svg id="fs-canvas" viewBox="0 0 1100 290" width="100%" height="260" style="background:#040916;border-radius:8px;cursor:grab;">
        <g id="fs-edges"></g>
        <g id="fs-nodes"></g>
      </svg>
      <div style="margin-top:6px;display:flex;gap:8px;align-items:center;">
        <span style="color:#94a3b8;font-size:11px;white-space:nowrap;">Dragged Layout JSON:</span>
        <input id="fs-layout-json" type="text" readonly style="width:100%;background:#040916;color:#22d3ee;border:1px solid #1e3a8a;border-radius:6px;padding:4px 8px;font-size:11px;font-family:monospace;" />
      </div>
    </div>
    <script>
    (function() {{
      const nodes = {nodes_js};
      const edges = {edges_js};
      const svg = document.getElementById('fs-canvas');
      const gEdges = document.getElementById('fs-edges');
      const gNodes = document.getElementById('fs-nodes');
      const coords = document.getElementById('fs-coords');
      const layoutInput = document.getElementById('fs-layout-json');
      const colors = {{
        SUCCESS: ['#10b981', '#064e3b'],
        RECOVERED: ['#22d3ee', '#083344'],
        FAILED: ['#ef4444', '#450a0a'],
        SKIPPED: ['#64748b', '#1e293b'],
        RUNNING: ['#f59e0b', '#451a03'],
        PENDING: ['#38bdf8', '#0f254a']
      }};
      let dragging = null, offsetX = 0, offsetY = 0;

      function syncLayoutText() {{
        const pos = {{}};
        nodes.forEach(n => {{ pos[n.id] = {{ x: n.x, y: n.y }}; }});
        const jsonStr = JSON.stringify(pos);
        layoutInput.value = jsonStr;
        try {{
          const parentInput = window.parent.document.querySelector('input[aria-label="Dragged Layout Sync"]');
          if (parentInput && parentInput.value !== jsonStr) {{
            const setter = Object.getOwnPropertyDescriptor(window.parent.HTMLInputElement.prototype, 'value').set;
            setter.call(parentInput, jsonStr);
            parentInput.dispatchEvent(new Event('input', {{ bubbles: true }}));
            parentInput.dispatchEvent(new Event('change', {{ bubbles: true }}));
            parentInput.dispatchEvent(new KeyboardEvent('keydown', {{ key: 'Enter', code: 'Enter', keyCode: 13, which: 13, bubbles: true }}));
          }}
        }} catch (_err) {{}}
      }}

      function draw() {{
        gEdges.innerHTML = '';
        gNodes.innerHTML = '';
        const byId = Object.fromEntries(nodes.map(n => [n.id, n]));
        edges.forEach(e => {{
          const s = byId[e.source], t = byId[e.target];
          if (!s || !t) return;
          const line = document.createElementNS('http://www.w3.org/2000/svg', 'line');
          line.setAttribute('x1', s.x + 72); line.setAttribute('y1', s.y + 28);
          line.setAttribute('x2', t.x + 72); line.setAttribute('y2', t.y + 28);
          line.setAttribute('stroke', e.condition === 'ON_SUCCESS' ? '#38bdf8' : '#f59e0b');
          line.setAttribute('stroke-width', '2');
          if (e.condition !== 'ON_SUCCESS') line.setAttribute('stroke-dasharray', '5,4');
          gEdges.appendChild(line);
        }});
        nodes.forEach(n => {{
          const [stroke, fill] = colors[n.status] || colors.PENDING;
          const g = document.createElementNS('http://www.w3.org/2000/svg', 'g');
          g.style.cursor = 'grab';
          const rect = document.createElementNS('http://www.w3.org/2000/svg', 'rect');
          rect.setAttribute('x', n.x); rect.setAttribute('y', n.y);
          rect.setAttribute('width', 145); rect.setAttribute('height', 56);
          rect.setAttribute('rx', 8); rect.setAttribute('fill', fill);
          rect.setAttribute('stroke', stroke); rect.setAttribute('stroke-width', '1.8');
          const t1 = document.createElementNS('http://www.w3.org/2000/svg', 'text');
          t1.setAttribute('x', n.x + 72); t1.setAttribute('y', n.y + 24);
          t1.setAttribute('text-anchor', 'middle'); t1.setAttribute('fill', '#f8fafc');
          t1.setAttribute('font-size', '11'); t1.setAttribute('font-weight', '700');
          t1.textContent = n.label.slice(0, 20);
          const t2 = document.createElementNS('http://www.w3.org/2000/svg', 'text');
          t2.setAttribute('x', n.x + 72); t2.setAttribute('y', n.y + 42);
          t2.setAttribute('text-anchor', 'middle'); t2.setAttribute('fill', stroke);
          t2.setAttribute('font-size', '10');
          t2.textContent = n.status;
          g.appendChild(rect); g.appendChild(t1); g.appendChild(t2);
          g.addEventListener('mousedown', (ev) => {{
            const pt = svg.createSVGPoint(); pt.x = ev.clientX; pt.y = ev.clientY;
            const loc = pt.matrixTransform(svg.getScreenCTM().inverse());
            dragging = n; offsetX = loc.x - n.x; offsetY = loc.y - n.y;
          }});
          gNodes.appendChild(g);
        }});
      }}

      svg.addEventListener('mousemove', (ev) => {{
        if (!dragging) return;
        const pt = svg.createSVGPoint(); pt.x = ev.clientX; pt.y = ev.clientY;
        const loc = pt.matrixTransform(svg.getScreenCTM().inverse());
        dragging.x = Math.max(5, Math.min(940, Math.round(loc.x - offsetX)));
        dragging.y = Math.max(5, Math.min(225, Math.round(loc.y - offsetY)));
        coords.textContent = dragging.id + ' (' + dragging.x + ', ' + dragging.y + ')';
        draw();
      }});
      window.addEventListener('mouseup', () => {{ dragging = null; syncLayoutText(); }});
      draw();
      syncLayoutText();
    }})();
    </script>
    """


class VisualWorkflowService:
    """Persists and loads visual workflow definitions in SQLite."""

    def __init__(self, db: DatabaseManager) -> None:
        self.db = db

    def save(self, defn: VisualWorkflowDefinition, *, created_by: str = "system") -> str:
        ok, errors = validate_visual_workflow(defn)
        if not ok:
            raise ValueError("; ".join(errors))
        return self.db.save_workflow_definition(
            name=defn.name,
            description=defn.description,
            nodes=[n.to_dict() for n in defn.nodes],
            edges=[e.to_dict() for e in defn.edges],
            created_by=created_by,
        )

    def load(self, name: str) -> VisualWorkflowDefinition | None:
        row = self.db.get_workflow_definition(name)
        if not row:
            return None
        return VisualWorkflowDefinition(
            name=row["name"],
            description=row["description"],
            nodes=[WorkflowNode(**n) for n in row.get("nodes", [])],
            edges=[WorkflowEdge(**e) for e in row.get("edges", [])],
        )
