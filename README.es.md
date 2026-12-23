<p align="center"><img src="assets/banner.svg" alt="PoE2 Build Planner Agent" width="100%"></p>

*English version: [README.md](README.md).*

Proyecto final de Procesamiento de Lenguaje Natural (Maestría en IA, USFQ). Un agente ReAct con Claude compara tu
personaje con una build guía y te dice qué comprar, qué pasivos cambiar, qué skills apagar y qué ascendencia tomar
según tu presupuesto. Cada recomendación se mide con el motor de Path of Building antes de entrar al plan.

Todo el proyecto está en `proyecto_final.ipynb`: el código (en celdas `%%writefile`), el experimento, la
evaluación y las conclusiones.

## Cómo ejecutarlo

Requiere Windows: el motor de Path of Building se carga desde sus librerías compiladas para Windows. Las alternativas para Linux y macOS están al inicio del notebook.

1. Crea un archivo `.env` junto al notebook con tu clave: `ANTHROPIC_API_KEY=...` (hay una plantilla en
   `.env.example`). Sin clave el notebook corre igual, pero solo con la línea base.
2. Abre `proyecto_final.ipynb` y ejecuta todas las celdas. La primera vez clona Path of Building en `vendor/`
   (unos 750 MB).
3. Los parámetros están en la sección 5 (`BUILD`, `GUIDE`, `OBJECTIVE`, `RESIST_FLOOR`).

## Servidor MCP

`poe2mcp/` ofrece el mismo motor como servidor MCP. Así un agente general (Hermes, Claude Code, Codex) hace el
razonamiento y no hace falta una clave de Anthropic. Se apoya en `planner/` sin modificarlo. El agente carga una
build por sesión y las demás herramientas trabajan sobre ella; cada cambio se mide con PoB antes de responder,
así que los números salen del motor y no del modelo.

<p align="center"><img src="assets/mcp_flow.svg" alt="El agente pide a poe2mcp, poe2mcp mide con Path of Building y la respuesta medida vuelve al agente" width="100%"></p>

| Herramienta | Qué hace |
|---|---|
| `load_build`, `list_characters` | Carga un personaje o build; lista los personajes de una cuenta en poe.ninja |
| `build_overview`, `get_stats` | Clase, DPS por skill, defensas, atributos frente a requisitos, problemas e items con sus rolls reales; cualquiera de las ~750 estadísticas de PoB por regex |
| `what_if` | Aplica items, pasivos y skills a la vez y devuelve las diferencias medidas |
| `search_passives`, `rank_passives`, `refund_candidates` | Busca nodos; ordena notables, keystones, sockets de joya y nodos de ascendencia alcanzables por ganancia por punto; ordena los nodos asignados por lo poco que se pierde al quitarlos |
| `find_uniques`, `rank_uniques` | Busca únicos en la base de datos de PoB por texto o etiquetas; los equipa en un slot y los ordena por ganancia medida con su precio de poe.ninja |
| `trade_stat_ids`, `trade_search`, `evaluate_listings`, `prices` | Ids de stats del trade, listings más baratos (API directa o navegador con sesión iniciada), listings ordenados por ganancia y ganancia por exalted, precios de poe.ninja |
| `pob_config`, `spirit_report` | Lee o cambia las condiciones de configuración de PoB; cuánto cuesta y aporta cada reserva de spirit |
| `compare_build` | Comparación con una build de referencia: estadísticas, pasivos, gemas e items por slot |
| `export_build` | Guarda la build modificada en la carpeta de builds de PoB y devuelve su código |
| `tree_changes_image` | PNG del árbol de pasivos con los nodos a poner (verde) y a quitar (rojo), con los caminos expandidos como en `what_if`; se guarda en `.cache/images/` salvo que se indique `out_path` |

`tree_changes_image` con el personaje de ejemplo (`builds/poe2.2.xml`): quita dos notables y un keystone que
`refund_candidates` mide con 0% de pérdida y usa los tres puntos en Melding (+17% EHP) y Turn the Clock
Forward (+3.2% DPS), sacados de `rank_passives`.

<p align="center"><img src="assets/tree_changes.gif" alt="Árbol de pasivos antes, el plan con nodos a quitar en rojo y a poner en verde, y después" width="70%"></p>

```bash
pip install -r requirements-mcp.txt
git clone --depth 1 -b dev https://github.com/PathOfBuildingCommunity/PathOfBuilding-PoE2.git vendor/PathOfBuilding-PoE2
python poe2mcp/check.py "Cuenta#1234/Personaje"   # prueba rápida (o un código PoB / ruta .xml)
```

El MCP necesita PoB actualizado (rama `dev`) para el árbol de pasivos de la liga actual. El commit fijo del
notebook solo sirve para reproducir los resultados del curso.

poe.ninja solo entrega los datos del personaje dentro de un navegador, así que cargar `Cuenta#1234/Personaje` o
una URL de poe.ninja requiere un navegador Chromium (Chrome, Brave, Edge) abierto con
`--remote-debugging-port=9222`. Los códigos PoB, enlaces de pobb.in y archivos XML funcionan sin él.

Se registra en el cliente MCP como servidor stdio con `python /ruta/al/repo/poe2mcp/server.py` y la variable
`PYTHONIOENCODING=utf-8`. El primer `load_build` tarda unos 12 s, así que conviene un timeout de 300 s. El
README en inglés tiene la tabla de módulos y un ejemplo de configuración.

## Datos incluidos

- `builds/`: el personaje exportado de Path of Building. Para usar otro, guarda su XML aquí.
- `guides/`: las guías, una carpeta por guía (variantes `.build` y URL de origen; los textos de las guías no se redistribuyen, ver `guides/README.md`). Se pueden agregar más con `GUIDE_SOURCES`.
- `wallet.example.toml`: plantilla del oro y la currency del jugador; el notebook la copia a `wallet.toml` (no se versiona).
- `data/`: el árbol de pasivos y el índice del RAG ya construido (93 páginas de poe2wiki).
- `reports/`: los reportes y métricas de las corridas finales, y los resultados de RAGAS. Volver a ejecutar la
  evaluación de RAGAS muestra estos resultados sin gastar.

## Fuentes externas

Path of Building Community PoE2 (MIT), el trade site oficial de PoE2, poe.ninja, poe2wiki.net (CC BY-NC-SA 3.0) y
el modelo de embeddings `BAAI/bge-small-en-v1.5` (MIT). Los detalles están en la sección 2 del notebook.
