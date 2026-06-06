---
name: f360-tool-designer
version: "1.0"
scope: project
owner: bertalanffy
trigger:
  keywords: ["yeni tool ekle", "tool yaz", "f360_ tool", "fusion tool"]
---

# f360-tool-designer

Fusion 360 MCP projesine yeni bir tool ekler. Her yeni tool 3 yerde değişiklik gerektirir.

## Adımlar

### 1. Tool dosyası seç veya oluştur
- Sketch işlemleri → `src/fusion360_mcp/tools/sketch.py`
- 3D feature → `src/fusion360_mcp/tools/features.py`
- Parametreler → `src/fusion360_mcp/tools/parameters.py`
- Export → `src/fusion360_mcp/tools/export.py`
- Yeni domain → yeni dosya + `server.py`'de `register` çağrısı ekle

### 2. Tool tanımı yaz

```python
registry.register(ToolEntry(
    definition=Tool(
        name="f360_<verb>",           # namespace: her zaman f360_ ile başla
        description=(
            "<Ne yapar — 1 cümle.> "
            "<Ne zaman çağrılır — önceki tool hangisi olmalı.> "
            "<Birim bilgisi — mm, deg, vb.> "
            "<Sınır veya özel durum.>"
        ),
        inputSchema={
            "type": "object",
            "properties": {
                "<arg>": {
                    "type": "number|string",
                    "description": "<LLM'in göreceği açıklama — birim dahil>"
                }
            },
            "required": ["<zorunlu arglar>"]
        }
    ),
    handler=lambda args: _<handler>(client, args)
))
```

**Description kalitesi = IP kalitesi.** Eksik açıklama = yanlış tool çağrısı.

### 3. Handler yaz

```python
async def _<handler>(client: FusionClient, args: dict) -> list[TextContent]:
    resp = await client.send(FusionRequest(tool="<add-in tool adı>", args=args))
    return [TextContent(type="text", text=resp.message or "<fallback>")]
```

### 4. Add-in dispatch'e ekle

`addin/fusion360_mcp_bridge/fusion360_mcp_bridge.py` → `_dispatch()` fonksiyonuna:

```python
if tool == "<add-in tool adı>":
    # Fusion API çağrısı
    # mm() helper ile birim dönüşümü
    return {"success": True, "message": "..."}
```

### 5. Test yaz

`tests/test_tools/test_<domain>.py` içinde MockFusionClient ile:
- Tool'un registry'de kayıtlı olduğunu doğrula
- Handler'ın doğru `tool` adıyla `client.send()` çağırdığını doğrula
- Hata durumunu (FusionOperationError) test et
