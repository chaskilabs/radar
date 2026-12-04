"""Six synthetic CVs (invented people, example.com addresses, no real personal data) for the /para-ti format eval.

Each CV is a header plus sections. `left`/`right` give the two-column layout (left column read first); one-column
renderings use header + left + right in that order, which is also the canonical TXT (the reference profile).
"""

CVS = [
    {
        "id": "cv1_es_backend",
        "head": ["Persona Ficticia Uno", "Desarrollador Backend Senior",
                 "Lima, Perú · persona.uno@example.com · +51 900 000 001"],
        "left": [
            ("Perfil", ["Desarrollador backend con 7 años de experiencia en Python y Go, diseñando APIs REST y "
                        "microservicios sobre AWS y Kubernetes. Me interesa la observabilidad y el rendimiento."]),
            ("Experiencia", [
                "Ingeniero de Software Senior, Pagos del Pacífico (2021 - hoy)",
                "- Diseñé APIs REST con Django y FastAPI sobre PostgreSQL y Redis.",
                "- Migré servicios a Kubernetes con Docker, Terraform y GitHub Actions.",
                "- Monitoreo con Prometheus y Grafana; colas con RabbitMQ y Kafka.",
                "Desarrollador Backend, Logística Andina (2017 - 2021)",
                "- Servicios en Go y Node.js, bases de datos MySQL y MongoDB.",
                "- Pruebas automatizadas con pytest y despliegue continuo con Jenkins.",
            ]),
            ("Educación", ["Ingeniería de Sistemas, Universidad Nacional de Ingeniería (2012 - 2017)"]),
        ],
        "right": [
            ("Habilidades", ["Python, Go, Django, FastAPI, PostgreSQL, Redis, Docker, Kubernetes, AWS, Terraform, "
                             "Kafka, Linux, Git"]),
            ("Idiomas", ["Español nativo", "Inglés avanzado (C1)"]),
        ],
    },
    {
        "id": "cv2_es_marketing_2col",
        "head": ["Persona Ficticia Dos", "Especialista en Marketing Digital",
                 "Bogotá, Colombia · persona.dos@example.com"],
        "left": [
            ("Contacto", ["persona.dos@example.com", "+57 300 000 0002", "Bogotá, Colombia"]),
            ("Habilidades", ["SEO", "SEM", "Google Ads", "Google Analytics", "Meta Ads", "HubSpot",
                             "Email marketing", "Copywriting", "Canva", "Excel"]),
            ("Idiomas", ["Español nativo", "Inglés intermedio (B2)"]),
        ],
        "right": [
            ("Perfil", ["Especialista en marketing digital con 5 años de experiencia en campañas de performance, "
                        "posicionamiento SEO y automatización de correo para marcas de consumo masivo."]),
            ("Experiencia", [
                "Especialista de Marketing Digital, Tienda Café Norte (2022 - hoy)",
                "- Gestioné campañas en Google Ads y Meta Ads con un presupuesto mensual de 40 mil dólares.",
                "- Mejoré el posicionamiento orgánico con una estrategia de SEO y contenidos.",
                "- Automaticé flujos de email marketing en HubSpot con pruebas A/B.",
                "Analista de Marketing, Agencia Creativa Sur (2019 - 2022)",
                "- Reportes semanales en Google Analytics y Looker Studio.",
                "- Gestión de redes sociales y calendario editorial.",
            ]),
            ("Educación", ["Administración de Empresas, Universidad del Valle (2014 - 2019)"]),
        ],
    },
    {
        "id": "cv3_en_data",
        "head": ["Fictional Person Three", "Data Analyst",
                 "Santiago, Chile · person.three@example.com"],
        "left": [
            ("Summary", ["Data analyst with 4 years of experience turning sales and operations data into "
                         "dashboards and forecasts. Strong in SQL, Python and Power BI."]),
            ("Experience", [
                "Data Analyst, Retail Andes SpA (2022 - present)",
                "- Built Power BI dashboards on top of a Snowflake warehouse used by 60 store managers.",
                "- Wrote SQL and dbt models; automated reports with Python (pandas) and Airflow.",
                "- Ran A/B tests and demand forecasting in scikit-learn.",
                "Business Intelligence Analyst, Mining Services Ltd (2020 - 2022)",
                "- Excel and Tableau reporting for maintenance KPIs; ETL with SSIS on SQL Server.",
            ]),
            ("Education", ["BSc Industrial Engineering, Universidad de Chile (2015 - 2020)"]),
        ],
        "right": [
            ("Skills", ["SQL, Python, pandas, Power BI, Tableau, Excel, dbt, Snowflake, Airflow, statistics"]),
            ("Languages", ["Spanish (native)", "English (C1)"]),
        ],
    },
    {
        "id": "cv4_pt_rh_2col",
        "head": ["Pessoa Fictícia Quatro", "Analista de Recursos Humanos",
                 "São Paulo, Brasil · pessoa.quatro@example.com"],
        "left": [
            ("Resumo", ["Analista de recursos humanos com 6 anos de experiência em recrutamento e seleção, "
                        "departamento pessoal e treinamento. Atuação com indicadores de turnover."]),
            ("Experiência", [
                "Analista de RH Pleno, Comércio Paulista Ltda (2021 - atual)",
                "- Recrutamento e seleção para vagas operacionais e administrativas.",
                "- Folha de pagamento, admissão e rescisão no eSocial.",
                "- Treinamento e desenvolvimento, avaliação de desempenho.",
                "Assistente de Departamento Pessoal, Indústria Têxtil Sul (2018 - 2021)",
                "- Controle de ponto, benefícios e relatórios em Excel.",
            ]),
            ("Formação", ["Gestão de Recursos Humanos, Universidade Paulista (2014 - 2018)"]),
        ],
        "right": [
            ("Competências", ["Recrutamento e seleção", "Folha de pagamento", "Departamento pessoal",
                              "Treinamento", "Excel avançado", "SAP"]),
            ("Idiomas", ["Português nativo", "Espanhol intermediário", "Inglês básico"]),
        ],
    },
    {
        "id": "cv5_es_contador_tables",
        "head": ["Persona Ficticia Cinco", "Contador Público Colegiado",
                 "Quito, Ecuador · persona.cinco@example.com · +593 90 000 0005"],
        "left": [
            ("Perfil profesional", ["Contador con 9 años de experiencia en contabilidad general, tributación y "
                                    "auditoría interna en empresas comerciales. Manejo de NIIF y cierres mensuales."]),
            ("Experiencia laboral", [
                "Jefe de Contabilidad, Distribuidora Andina S.A. (2019 - actualidad)",
                "- Estados financieros bajo NIIF, conciliaciones bancarias y cierres contables.",
                "- Declaraciones tributarias y anexos ante el SRI.",
                "- Implementé SAP Business One y presupuestos en Excel.",
                "Asistente Contable, Estudio Contable Mitad del Mundo (2015 - 2019)",
                "- Cuentas por pagar y cuentas por cobrar, nómina y facturación electrónica.",
            ]),
            ("Formación", ["Contabilidad y Auditoría, Universidad Central del Ecuador (2010 - 2015)"]),
        ],
        "right": [
            ("Herramientas", ["SAP Business One", "Excel avanzado", "Power BI", "QuickBooks"]),
            ("Idiomas", ["Español nativo", "Inglés intermedio"]),
        ],
    },
    {
        "id": "cv6_es_enfermera",
        "head": ["Persona Ficticia Seis", "Enfermera Asistencial",
                 "Santiago, Chile · persona.seis@example.com"],
        "left": [
            ("Perfil", ["Enfermera con 3 años de experiencia en hospitalización y urgencias. Cuidado del paciente, "
                        "administración de medicamentos y educación en salud."]),
            ("Experiencia", [
                "Enfermera Clínica, Clínica Ñuñoa (2022 - hoy)",
                "- Atención de pacientes en urgencias, triage y curaciones avanzadas.",
                "- Registro clínico electrónico y coordinación con el equipo médico.",
                "Enfermera, Hospital Regional de Valparaíso (2021 - 2022)",
                "- Hospitalización de adultos, control de signos vitales y toma de muestras.",
            ]),
            ("Formación", ["Licenciatura en Enfermería, Universidad de Valparaíso (2016 - 2021)",
                           "Curso de soporte vital básico (BLS) y RCP, 2023"]),
        ],
        "right": [
            ("Competencias", ["Urgencias, triage, curaciones, administración de medicamentos, RCP, "
                              "trabajo en equipo, Microsoft Office"]),
            ("Idiomas", ["Español nativo", "Inglés básico"]),
        ],
    },
]

TWO_COL = {"cv2_es_marketing_2col", "cv4_pt_rh_2col", "cv5_es_contador_tables"}


def lines(cv, parts=("left", "right")):
    out = list(cv["head"]) + [""]
    for part in parts:
        for head, body in cv[part]:
            out.append(head)
            out.extend(body)
            out.append("")
    return out


def text(cv):
    return "\n".join(lines(cv)).strip() + "\n"
