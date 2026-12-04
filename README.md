# radar empleos

Buscador de empleo que lee las ofertas directo de las empresas, con foco en Latinoamérica.
En vivo: **https://jobs.chaskilabs.com**

*A job search engine that reads openings straight from employers' own career sites, focused on Latin America. Source available for review only; see [LICENSE](LICENSE).*

## Qué hace

- **Lee ofertas en la fuente.** Más de 15 plataformas de postulación (Greenhouse, Lever, Ashby, Workable, Workday, Personio, Teamtailor, Recruitee, Oracle HCM, SAP SuccessFactors y otras) y cualquier bolsa de trabajo propia que publique datos estándar `schema.org/JobPosting` (JSON-LD o microdata).
- **Respeta a las fuentes.** Lee `robots.txt` en cada consulta, va despacio por servidor y no usa portales cuyos términos lo prohíben. De cada oferta muestra un resumen corto y el enlace a la postulación oficial.
- **Mantiene la lista limpia.** Cierra ofertas que desaparecen, marca anuncios fantasma (republicados o abiertos por meses), detecta señales de estafa y excluye agencias que duplican avisos.
- **Clasifica sin IA.** Habilidades (taxonomía ESCO más términos propios), área y especialidad (17 áreas con áreas relacionadas) y nivel del puesto (de prácticas a dirección), con reglas en español, inglés y portugués. Cada clasificador tiene un conjunto de evaluación etiquetado a ciegas en `engine/tests/*_eval`.
- **"Ofertas para ti".** Sueltas tu CV y ves las ofertas que encajan, con el porqué. El CV se lee **en el navegador** (PDF con orden por columnas, DOCX, DOC, ODT, RTF, HTML, texto y fotos o escaneos con OCR) y nunca se envía al servidor: solo viaja un perfil anónimo de etiquetas.
- **Sin recargas.** Filtros por país, modalidad, fecha, área y nivel que actualizan la lista en el lugar.

## Arquitectura

Python 3 con solo la librería estándar, SQLite en modo WAL, sin frameworks.

```
engine/   rastreo, fuentes, calidad, habilidades, áreas y niveles (pasadas incrementales con tiempo límite)
web/      servidor http.server, índice en memoria con caché en disco, páginas y JS sin dependencias
deploy/   unidades systemd (web, rastreo cada 15 min, respaldo diario) y empaquetado
```

## Pruebas

```
cd engine && python -m pytest -q tests
cd web && python -m pytest -q tests
```

Las pinturas de dominio público del diseño no están en el repositorio (`python web/tools/atlas_download.py`); sin ellas, las pruebas que las usan se omiten.

## Licencia

Código visible solo para lectura y evaluación. No se permite usarlo, copiarlo, modificarlo ni redistribuirlo sin permiso escrito de Chaski Labs. Los componentes de terceros conservan sus licencias. Detalle en [LICENSE](LICENSE).

Contacto: hello@chaskilabs.com
