"""Fusion 360 MCP Bridge add-in.

Architecture:
  TCP server (worker thread, port 9876)
    → fires CustomEvent to main thread
    → Fusion API runs on main thread (thread-safety requirement)
    → result returned to worker thread via threading.Event
    → TCP response sent back to MCP server

Critical invariants:
  1. All adsk.fusion API calls MUST happen on the Fusion main thread.
  2. _handlers list prevents CustomEventHandler from being garbage-collected.
  3. Fusion internal unit is centimeters — convert mm args here, not in the caller.
"""

from __future__ import annotations

import json
import logging
import math
import socket
import threading
import traceback
import uuid

import adsk.core
import adsk.fusion

logger = logging.getLogger(__name__)

HOST = "127.0.0.1"
PORT = 9876
TIMEOUT = 30.0
CUSTOM_EVENT_ID = "fusion_mcp_bridge_execute"

app: adsk.core.Application | None = None
ui: adsk.core.UserInterface | None = None

_handlers: list = []          # GC protection for event handlers
_pending: dict[str, dict] = {}  # request_id → {event, result}
_stop_flag = threading.Event()
_server_thread: threading.Thread | None = None


# ---------------------------------------------------------------------------
# Unit conversion
# ---------------------------------------------------------------------------

def mm(value: float) -> float:
    """Convert millimeters to centimeters (Fusion internal unit)."""
    return value * 0.1


# ---------------------------------------------------------------------------
# Tool dispatch — add new tools here
# ---------------------------------------------------------------------------

def _dispatch(tool: str, args: dict) -> dict:
    assert app is not None
    design = adsk.fusion.Design.cast(app.activeProduct)
    if design is None:
        return {"success": False, "error": "No active Fusion design. Open or create a design first."}
    root = design.rootComponent

    if tool == "create_sketch":
        plane_map = {
            "XY": root.xYConstructionPlane,
            "XZ": root.xZConstructionPlane,
            "YZ": root.yZConstructionPlane,
        }
        plane_name = args.get("plane", "XY")
        if plane_name not in plane_map:
            return {"success": False, "error": f"Unknown plane: {plane_name}"}
        sketch = root.sketches.add(plane_map[plane_name])
        return {"success": True, "message": f"Sketch '{sketch.name}' created on {plane_name}"}

    if tool == "draw_rectangle":
        sketch = root.sketches.item(root.sketches.count - 1)
        lines = sketch.sketchCurves.sketchLines
        p0 = adsk.core.Point3D.create(0, 0, 0)
        p1 = adsk.core.Point3D.create(mm(args["width_mm"]), mm(args["height_mm"]), 0)
        lines.addTwoPointRectangle(p0, p1)
        return {"success": True, "message": f"Rectangle {args['width_mm']}×{args['height_mm']} mm drawn"}

    if tool == "draw_circle":
        sketch = root.sketches.item(root.sketches.count - 1)
        center = adsk.core.Point3D.create(0, 0, 0)
        sketch.sketchCurves.sketchCircles.addByCenterRadius(center, mm(args["diameter_mm"] / 2))
        return {"success": True, "message": f"Circle ⌀{args['diameter_mm']} mm drawn"}

    if tool == "extrude":
        sketch = root.sketches.item(root.sketches.count - 1)
        if sketch.profiles.count == 0:
            return {"success": False, "error": "No closed profile in sketch. Draw a closed shape first."}
        profile = sketch.profiles.item(0)
        ext_feats = root.features.extrudeFeatures
        dist = adsk.core.ValueInput.createByReal(mm(args["distance_mm"]))
        ext_input = ext_feats.createInput(
            profile, adsk.fusion.FeatureOperations.NewBodyFeatureOperation
        )
        ext_input.setDistanceExtent(False, dist)
        ext_feats.add(ext_input)
        return {"success": True, "message": f"Extruded {args['distance_mm']} mm"}

    if tool == "fillet":
        bodies = root.bRepBodies
        if bodies.count == 0:
            return {"success": False, "error": "No solid body to fillet."}
        body = bodies.item(bodies.count - 1)
        edges = adsk.core.ObjectCollection.create()
        for edge in body.edges:
            edges.add(edge)
        fillet_feats = root.features.filletFeatures
        radius = adsk.core.ValueInput.createByReal(mm(args["radius_mm"]))
        fillet_input = fillet_feats.createInput()
        fillet_input.addConstantRadiusEdgeSet(edges, radius, True)
        fillet_feats.add(fillet_input)
        return {"success": True, "message": f"Fillet R{args['radius_mm']} mm applied"}

    if tool == "shell":
        bodies = root.bRepBodies
        if bodies.count == 0:
            return {"success": False, "error": "No solid body to shell."}
        body = bodies.item(bodies.count - 1)
        # Remove the largest face (top face by area heuristic)
        faces = adsk.core.ObjectCollection.create()
        top_face = max(body.faces, key=lambda f: f.area)
        faces.add(top_face)
        shell_feats = root.features.shellFeatures
        thickness = adsk.core.ValueInput.createByReal(mm(args["thickness_mm"]))
        shell_input = shell_feats.createInput(faces, False)
        shell_input.insideThickness = thickness
        shell_feats.add(shell_input)
        return {"success": True, "message": f"Shell {args['thickness_mm']} mm wall applied"}

    if tool == "set_parameter":
        param = design.userParameters.itemByName(args["name"])
        if param is None:
            return {"success": False, "error": f"Parameter not found: {args['name']}"}
        unit = args.get("unit", "mm")
        param.expression = f"{args['value']} {unit}"
        return {"success": True, "message": f"{args['name']} = {args['value']} {unit}"}

    if tool == "list_parameters":
        params = design.userParameters
        data = {
            params.item(i).name: f"{params.item(i).value * 10:.4f} mm"
            for i in range(params.count)
        }
        return {"success": True, "message": f"{params.count} parameters found", "data": data}

    if tool == "export_step":
        export_mgr = design.exportManager
        options = export_mgr.createSTEPExportOptions(args["filepath"])
        export_mgr.execute(options)
        return {"success": True, "message": f"STEP exported to {args['filepath']}"}

    if tool == "revolve":
        sketch = root.sketches.item(root.sketches.count - 1)
        if sketch.profiles.count == 0:
            return {"success": False, "error": "No closed profile in sketch."}
        profile = sketch.profiles.item(0)
        axis_map = {
            "X": root.xConstructionAxis,
            "Y": root.yConstructionAxis,
        }
        axis_name = args.get("axis", "X")
        axis = axis_map.get(axis_name)
        if axis is None:
            return {"success": False, "error": f"Unknown axis: {axis_name}. Use X or Y."}
        angle_deg = float(args.get("angle_deg", 360))
        revolve_feats = root.features.revolveFeatures
        revolve_input = revolve_feats.createInput(
            profile, axis, adsk.fusion.FeatureOperations.NewBodyFeatureOperation
        )
        angle_val = adsk.core.ValueInput.createByReal(math.radians(angle_deg))
        revolve_input.setAngleExtent(False, angle_val)
        revolve_feats.add(revolve_input)
        return {"success": True, "message": f"Revolve {angle_deg}° around {axis_name}-axis complete"}

    if tool == "hole":
        bodies = root.bRepBodies
        if bodies.count == 0:
            return {"success": False, "error": "No solid body — run f360_extrude or f360_revolve first."}
        body = bodies.item(bodies.count - 1)
        # Find the top face (highest Z midpoint)
        top_face = max(body.faces, key=lambda f: f.boundingBox.maxPoint.z)
        hole_feats = root.features.holeFeatures
        dia = adsk.core.ValueInput.createByReal(mm(args["diameter_mm"]))
        hole_input = hole_feats.createSimpleInput(dia)
        point = adsk.core.Point3D.create(mm(args["x_mm"]), mm(args["y_mm"]), top_face.boundingBox.maxPoint.z)
        hole_input.setPositionByPoint(top_face, point)
        hole_type = args.get("hole_type", "through")
        if hole_type == "through":
            hole_input.setAllExtent(False)
        else:
            depth_mm = args.get("depth_mm")
            if depth_mm is None:
                return {"success": False, "error": "depth_mm is required for blind and tapped holes."}
            hole_input.setDistanceExtent(adsk.core.ValueInput.createByReal(mm(depth_mm)))
        hole_feats.add(hole_input)
        label = f"⌀{args['diameter_mm']}mm {hole_type} hole at ({args['x_mm']}, {args['y_mm']})"
        return {"success": True, "message": label}

    if tool == "hole_pattern":
        bodies = root.bRepBodies
        if bodies.count == 0:
            return {"success": False, "error": "No solid body — run f360_extrude or f360_revolve first."}
        body = bodies.item(bodies.count - 1)
        top_face = max(body.faces, key=lambda f: f.boundingBox.maxPoint.z)
        hole_feats = root.features.holeFeatures
        dia = adsk.core.ValueInput.createByReal(mm(args["hole_diameter_mm"]))
        bcd_r = mm(args["bolt_circle_dia_mm"] / 2)
        count = int(args["count"])
        hole_type = args.get("hole_type", "through")
        depth_mm = args.get("depth_mm")
        z = top_face.boundingBox.maxPoint.z
        created = 0
        for i in range(count):
            angle = math.radians(i * 360 / count)
            x = bcd_r * math.cos(angle)
            y = bcd_r * math.sin(angle)
            hole_input = hole_feats.createSimpleInput(dia)
            point = adsk.core.Point3D.create(x, y, z)
            hole_input.setPositionByPoint(top_face, point)
            if hole_type == "through":
                hole_input.setAllExtent(False)
            else:
                if depth_mm is None:
                    return {"success": False, "error": "depth_mm required for blind hole pattern."}
                hole_input.setDistanceExtent(adsk.core.ValueInput.createByReal(mm(depth_mm)))
            hole_feats.add(hole_input)
            created += 1
        return {"success": True, "message": f"{created}× ⌀{args['hole_diameter_mm']}mm holes on BCD {args['bolt_circle_dia_mm']}mm"}

    if tool == "export_stl":
        mesh_map = {
            "low": adsk.fusion.MeshRefinementSettings.MeshRefinementLow,
            "medium": adsk.fusion.MeshRefinementSettings.MeshRefinementMedium,
            "high": adsk.fusion.MeshRefinementSettings.MeshRefinementHigh,
        }
        export_mgr = design.exportManager
        options = export_mgr.createSTLExportOptions(root)
        options.meshRefinement = mesh_map.get(args.get("mesh_refinement", "medium"))
        options.filename = args["filepath"]
        export_mgr.execute(options)
        return {"success": True, "message": f"STL exported to {args['filepath']}"}

    return {"success": False, "error": f"Unknown tool: {tool}"}


# ---------------------------------------------------------------------------
# Custom event handler (Fusion main thread)
# ---------------------------------------------------------------------------

class _BridgeEventHandler(adsk.core.CustomEventHandler):
    def notify(self, args: adsk.core.CustomEventArgs) -> None:
        try:
            data = json.loads(args.additionalInfo)
            req_id: str = data["id"]
            result = _dispatch(data["tool"], data["args"])
        except Exception:
            result = {"success": False, "error": traceback.format_exc()}
        finally:
            _pending[req_id]["result"] = result
            _pending[req_id]["event"].set()


# ---------------------------------------------------------------------------
# TCP server (worker thread)
# ---------------------------------------------------------------------------

def _handle_client(conn: socket.socket) -> None:
    try:
        raw = b""
        while not raw.endswith(b"\n"):
            chunk = conn.recv(1024)
            if not chunk:
                break
            raw += chunk

        data = json.loads(raw.decode())
        req_id = str(uuid.uuid4())
        evt = threading.Event()
        _pending[req_id] = {"event": evt, "result": None}

        assert app is not None
        app.fireCustomEvent(
            CUSTOM_EVENT_ID,
            json.dumps({"id": req_id, "tool": data["tool"], "args": data["args"]}),
        )

        evt.wait(timeout=TIMEOUT)
        result = _pending.pop(req_id, {}).get("result") or {
            "success": False,
            "error": "Timeout waiting for Fusion main thread",
        }
        conn.sendall(json.dumps(result).encode() + b"\n")

    except Exception:
        conn.sendall(
            json.dumps({"success": False, "error": traceback.format_exc()}).encode() + b"\n"
        )
    finally:
        conn.close()


def _tcp_server_loop() -> None:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as srv:
        srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        srv.bind((HOST, PORT))
        srv.listen(5)
        srv.settimeout(1.0)
        logger.info("Fusion MCP bridge listening on %s:%d", HOST, PORT)
        while not _stop_flag.is_set():
            try:
                conn, _ = srv.accept()
                threading.Thread(target=_handle_client, args=(conn,), daemon=True).start()
            except socket.timeout:
                continue


# ---------------------------------------------------------------------------
# Add-in lifecycle
# ---------------------------------------------------------------------------

def run(context) -> None:  # noqa: ANN001
    global app, ui, _server_thread
    app = adsk.core.Application.get()
    ui = app.userInterface

    custom_event = app.registerCustomEvent(CUSTOM_EVENT_ID)
    handler = _BridgeEventHandler()
    custom_event.add(handler)
    _handlers.append(handler)  # prevent GC

    _stop_flag.clear()
    _server_thread = threading.Thread(target=_tcp_server_loop, daemon=True)
    _server_thread.start()

    ui.messageBox("Fusion MCP bridge started — listening on port 9876")


def stop(context) -> None:  # noqa: ANN001
    _stop_flag.set()
    app.unregisterCustomEvent(CUSTOM_EVENT_ID)
    if ui:
        ui.messageBox("Fusion MCP bridge stopped")
