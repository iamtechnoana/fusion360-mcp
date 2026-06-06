# Changelog

Keep a Changelog formatı — https://keepachangelog.com

## [Unreleased]

### Planlanan
- `error_enricher.py` — LLM-readable hata zenginleştirme (retryable/retry_with)
- `snapshot.py` — rollback mekanizması
- `f360_generate_variants` MCP tool — pipeline'ı Claude'dan çağır
- `f360_revolve` tapped delik desteği
- `tests/fusion_mocks.py` — merkezi adsk mock kütüphanesi

---

## [0.1.0] — 2026-06-06

### Eklendi
- MCP server (`src/fusion360_mcp/server.py`) — resmi `mcp` kütüphanesi, stdio transport
- Fusion 360 add-in TCP bridge (`addin/fusion360_mcp_bridge/`) — CustomEvent + worker thread mimarisi
- **Sketch tools**: `f360_create_sketch`, `f360_draw_rectangle`, `f360_draw_circle`
- **Feature tools**: `f360_extrude`, `f360_fillet`, `f360_shell`, `f360_revolve`
- **Hole tools**: `f360_hole` (through/blind/tapped), `f360_hole_pattern` (bolt circle)
- **Parameter tools**: `f360_set_parameter`, `f360_list_parameters`
- **Export tools**: `f360_export_step`, `f360_export_stl`
- `pipeline.py` — batch export orkestrasyonu, `generate_variants()`, `PipelineReport`
- `ToolRegistry` — modüler tool kayıt sistemi, injectable `FusionClient`
- `MockFusionClient` — Fusion olmadan birim testi
- 24 test (pytest, asyncio)
- Claude Code MCP entegrasyonu — project scope kayıt
- Vault dokümantasyonu: `INDEX.md`, `knowledge/`, `tools/CATALOG.md`, `kontrol-karti.md`
- Rol bazlı workflow: `rol-promptlari.md` (Architect/Builder/Tester/Reviewer/Debugger)

### Teknik Kararlar
- Fusion iç birimi CM — mm→cm dönüşümü yalnızca add-in'de `mm()` helper ile
- `_handlers` modül listesi — GC koruması zorunlu
- Async executor — TCP I/O event loop'u bloklamaz
- `f360_` prefix — tool namespace, multi-server ortamda çakışma önler

---

<!-- bağlantılar -->
[Unreleased]: https://github.com/bertalanffy-labs/fusion360-mcp/compare/v0.1.0...HEAD
[0.1.0]: https://github.com/bertalanffy-labs/fusion360-mcp/releases/tag/v0.1.0
