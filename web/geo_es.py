"""Country names in Spanish (ISO-2) and region membership for the "puedo postular desde" filter.

Kept separate from engine/geo.py on purpose: the web only reads the DB and must not depend on
engine code that another process may be changing. LATAM, EU and NA mirror engine/geo.py.
"""

COUNTRIES = {
    "AR": "Argentina", "BO": "Bolivia", "BR": "Brasil", "CL": "Chile", "CO": "Colombia",
    "CR": "Costa Rica", "CU": "Cuba", "DO": "Rep. Dominicana", "EC": "Ecuador", "SV": "El Salvador",
    "GT": "Guatemala", "HN": "Honduras", "MX": "México", "NI": "Nicaragua", "PA": "Panamá",
    "PY": "Paraguay", "PE": "Perú", "PR": "Puerto Rico", "UY": "Uruguay", "VE": "Venezuela",
    "BZ": "Belice", "GY": "Guyana", "SR": "Surinam", "HT": "Haití", "JM": "Jamaica",
    "TT": "Trinidad y Tobago",
    "US": "Estados Unidos", "CA": "Canadá",
    "AT": "Austria", "BE": "Bélgica", "BG": "Bulgaria", "HR": "Croacia", "CY": "Chipre",
    "CZ": "Chequia", "DK": "Dinamarca", "EE": "Estonia", "FI": "Finlandia", "FR": "Francia",
    "DE": "Alemania", "GR": "Grecia", "HU": "Hungría", "IE": "Irlanda", "IT": "Italia",
    "LV": "Letonia", "LT": "Lituania", "LU": "Luxemburgo", "MT": "Malta", "NL": "Países Bajos",
    "PL": "Polonia", "PT": "Portugal", "RO": "Rumania", "SK": "Eslovaquia", "SI": "Eslovenia",
    "ES": "España", "SE": "Suecia", "GB": "Reino Unido", "CH": "Suiza", "NO": "Noruega",
    "IS": "Islandia", "UA": "Ucrania", "RS": "Serbia", "TR": "Turquía", "GE": "Georgia",
    "AM": "Armenia", "AL": "Albania", "BA": "Bosnia y Herzegovina", "MD": "Moldavia",
    "ME": "Montenegro", "MK": "Macedonia del Norte",
    "AE": "Emiratos Árabes", "SA": "Arabia Saudita", "QA": "Catar", "IL": "Israel",
    "EG": "Egipto", "MA": "Marruecos", "TN": "Túnez", "JO": "Jordania",
    "ZA": "Sudáfrica", "NG": "Nigeria", "KE": "Kenia", "GH": "Ghana", "RW": "Ruanda",
    "IN": "India", "PK": "Pakistán", "BD": "Bangladés", "LK": "Sri Lanka", "SG": "Singapur",
    "MY": "Malasia", "ID": "Indonesia", "TH": "Tailandia", "VN": "Vietnam", "PH": "Filipinas",
    "JP": "Japón", "KR": "Corea del Sur", "CN": "China", "HK": "Hong Kong", "TW": "Taiwán",
    "AU": "Australia", "NZ": "Nueva Zelanda",
}

LATAM = set("AR BO BR CL CO CR CU DO EC SV GT HN MX NI PA PY PE PR UY VE BZ GY SR HT JM TT".split())
EU = set("AT BE BG HR CY CZ DK EE FI FR DE GR HU IE IT LV LT LU MT NL PL PT RO SK SI ES SE".split())
EUROPE = EU | set("GB CH NO IS LI UA RS ME MK AL BA MD BY GE AM AZ TR".split())
NA = {"US", "CA"}
MENA = set("AE SA QA KW BH OM JO LB IL EG MA TN DZ IQ LY YE PS SY".split())
AFRICA = set("ZA NG KE GH EG MA TN DZ ET UG RW TZ SN CI CM ZW ZM".split())
APAC = set("AU NZ JP KR CN HK TW SG MY ID TH VN PH IN PK BD LK NP".split())

# The engine stores region "EU" for any Europe mention (engine/geo.py maps EU -> EUROPE).
# Mirrors engine geo.QUERY_REGION_MEMBERS. AMER is absent on purpose: "Americas"/"AMER" is often a
# US-only sales territory, so it never stands for LATAM or for a country list (engine classify.eligible_for).
REGION_MEMBERS = {
    "LATAM": LATAM,
    "EU": EUROPE,
    "NA": NA,
    "EMEA": EUROPE | MENA | AFRICA,
    "MENA": MENA,
    "AFRICA": AFRICA,
    "APAC": APAC,
}

REGION_NAMES = {
    "LATAM": "Latinoamérica", "EU": "Europa", "NA": "Norteamérica", "AMER": "Américas",
    "EMEA": "EMEA", "MENA": "Medio Oriente y Norte de África", "AFRICA": "África", "APAC": "Asia-Pacífico",
}


def regions_for(country):
    """Regions (as stored by the engine) whose members include this ISO-2 country."""
    return sorted(r for r, members in REGION_MEMBERS.items() if country in members)


def country_options():
    return sorted(COUNTRIES.items(), key=lambda kv: kv[1])
