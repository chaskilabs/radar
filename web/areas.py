"""Functional area / specialty / level for the web: labels, validation of filter values and the adjacency used by the
search filter "incluir áreas relacionadas" and by /para-ti. The classification itself runs in the engine
(engine/area_pass.py -> table job_area); this module only reads engine/skills/areas.json through engine/areamatch.py,
so ids, labels, adjacency and the rules version are the engine's own.

Ids: area "operaciones", specialty "operaciones.logistica", level "jefatura". Positions (used by the in-memory index):
area 1..n in taxonomy order (0 = unknown), specialty 1..m, level 1..7.
"""
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ENGINE = os.path.normpath(os.path.join(HERE, "..", "engine"))
if ENGINE not in sys.path:
    sys.path.append(ENGINE)

try:
    import areamatch as _am
    AR = _am.load()
except (ImportError, OSError, ValueError, KeyError) as _ex:  # the site keeps working without the area filters
    sys.stderr.write(f"areas: taxonomy unavailable ({type(_ex).__name__})\n")
    AR = None

LEVEL_ORDER = ("practicas", "junior", "analista", "senior", "jefatura", "gerencia", "direccion")
# the old skills seniority (job_skills / the CV extractor) seen as a level, and back (the /para-ti editor keeps both)
LEVEL_TO_SENIORITY = {"practicas": "intern", "junior": "junior", "analista": "mid", "senior": "senior",
                      "jefatura": "lead", "gerencia": "head", "direccion": "director"}

if AR is not None:
    VERSION = AR.version
    AREA_IDS = tuple(AR.area_ids)
    SPEC_IDS = tuple(AR.spec_ids)
    LEVEL_IDS = tuple(AR.level_ids)
    AREA_LABEL = dict(AR.area_label)
    SPEC_LABEL = dict(AR.spec_label)
    LEVEL_LABEL = dict(AR.level_label)
    RELATED = {k: tuple(v) for k, v in AR.related.items()}
else:
    VERSION, AREA_IDS, SPEC_IDS, LEVEL_IDS = "", (), (), LEVEL_ORDER
    AREA_LABEL, SPEC_LABEL, RELATED = {}, {}, {}
    LEVEL_LABEL = {"practicas": "Prácticas", "junior": "Junior", "analista": "Analista", "senior": "Senior",
                   "jefatura": "Jefatura", "gerencia": "Gerencia", "direccion": "Dirección"}

AREA_POS = {a: i + 1 for i, a in enumerate(AREA_IDS)}
SPEC_POS = {s: i + 1 for i, s in enumerate(SPEC_IDS)}
LEVEL_POS = {lv: i + 1 for i, lv in enumerate(LEVEL_IDS)}
LEVEL_RANK = {lv: i for i, lv in enumerate(LEVEL_ORDER)}
SPECS_OF = {a: tuple(s for s in SPEC_IDS if s.split(".", 1)[0] == a) for a in AREA_IDS}


def valid_target(v):
    return isinstance(v, str) and (v in AREA_POS or v in SPEC_POS)


def label(target):
    """Display label: "Operaciones" or "Operaciones: Logística y cadena de suministro"."""
    if target in SPEC_LABEL:
        return AREA_LABEL[target.split(".", 1)[0]] + ": " + SPEC_LABEL[target]
    return AREA_LABEL.get(target, target)


def area_of(target):
    return target.split(".", 1)[0]


def expand(target, related=False):
    """(area ids, spec ids, generic area ids) a filter value selects: every job of the areas, the jobs of the
    specialties, and the jobs of the generic areas that have no specialty. An area selects all its jobs; a specialty
    only its own. With related: the adjacent specialties / areas of the adjacency map (for an area: those of the area
    and of each of its specialties) and, for a specialty, its own area's jobs without a specialty ("Operations
    Manager" next to "Jefe de Almacén")."""
    areas, specs, generic = set(), set(), set()
    if target in AREA_POS:
        areas.add(target)
        keys = (target,) + SPECS_OF.get(target, ())
    elif target in SPEC_POS:
        specs.add(target)
        keys = (target,)
        if related:
            generic.add(area_of(target))
    else:
        return areas, specs, generic
    if related:
        for k in keys:
            for r in RELATED.get(k, ()):
                (specs if "." in r else areas).add(r)
    return areas, specs, generic - areas


def positions(target, related=False):
    """(area positions, spec positions, generic area positions) for the in-memory index."""
    areas, specs, generic = expand(target, related)
    return (frozenset(AREA_POS[a] for a in areas), frozenset(SPEC_POS[s] for s in specs),
            frozenset(AREA_POS[a] for a in generic))


def relation(job_area, job_spec, target):
    """How a job (area id, spec id or None) relates to a profile target: 'spec' (same specialty), 'area' (same area:
    one family of work), 'near' (adjacent in the map), or None."""
    if not job_area:
        return None
    if job_spec and target == job_spec:
        return "spec"
    if area_of(target) == job_area:
        return "area"
    for k in (job_spec, job_area):
        if k and (target in RELATED.get(k, ()) or (area_of(target) in RELATED.get(k, ()) and "." in target)):
            return "near"
    return None


def options():
    """[(area id, area label, [(spec id, spec label)])] for the filter select."""
    return [(a, AREA_LABEL[a], [(s, SPEC_LABEL[s]) for s in SPECS_OF[a]]) for a in AREA_IDS]
