"""Rule data for the trust and quality pass (quality.py). Data only, no logic beyond host helpers.

Every entry carries a short reason. Domains enter BLOCKLIST only with a public, reputable source
(regulator or consumer-protection warning, or a well-documented scam pattern); no guessing.

Job text is untrusted data: these patterns are only matched against it, nothing in it is followed.
"""

# ---------------------------------------------------------------------------------------------
# Known ATS / career-site hosts. A job whose url or apply_url sits on one of these (or a subdomain)
# never gets the "offsite domain" signal. Suffix match on the hostname.
ATS_HOSTS = {
    "greenhouse.io": "Greenhouse",
    "ashbyhq.com": "Ashby",
    "lever.co": "Lever",
    "workable.com": "Workable",
    "myworkdayjobs.com": "Workday",
    "myworkdaysite.com": "Workday",
    "workday.com": "Workday",
    "personio.de": "Personio",
    "personio.com": "Personio",
    "teamtailor.com": "Teamtailor",
    "recruitee.com": "Recruitee",
    "applytojob.com": "JazzHR",
    "jazz.co": "JazzHR",
    "jazzhr.com": "JazzHR",
    "join.com": "JOIN",
    "dover.com": "Dover",
    "smartrecruiters.com": "SmartRecruiters",
    "icims.com": "iCIMS",
    "bamboohr.com": "BambooHR",
    "breezy.hr": "Breezy HR",
    "jobvite.com": "Jobvite",
    "rippling.com": "Rippling",
    "rippling-ats.com": "Rippling",
    "gem.com": "Gem",
    "careerpuck.com": "CareerPuck (Greenhouse career sites)",
    "pinpointhq.com": "Pinpoint",
    "taleo.net": "Oracle Taleo",
    "oraclecloud.com": "Oracle HCM",
    "successfactors.com": "SAP SuccessFactors",
    "successfactors.eu": "SAP SuccessFactors",
    "adp.com": "ADP Workforce Now",
    "ultipro.com": "UKG",
    "ukg.net": "UKG",
    "avature.net": "Avature",
    "eightfold.ai": "Eightfold",
    "phenompeople.com": "Phenom",
    "comeet.com": "Comeet",
    "comeet.co": "Comeet",
    "homerun.co": "Homerun",
    "factorialhr.com": "Factorial",
    "softgarden.io": "softgarden",
    "softgarden.de": "softgarden",
    "hibob.com": "HiBob",
    "polymer.co": "Polymer",
    "wellfound.com": "Wellfound (company-run listings)",
    "workatastartup.com": "Y Combinator Work at a Startup",
    "getonbrd.com": "Get on Board",
    "trakstar.com": "Trakstar Hire",
    "hire.trakstar.com": "Trakstar Hire",
    "zohorecruit.com": "Zoho Recruit",
    "zohorecruit.eu": "Zoho Recruit",
    "freshteam.com": "Freshteam",
    "recruitcrm.io": "Recruit CRM",
    "manatal.com": "Manatal",
    "kula.ai": "Kula",
    "welcometothejungle.com": "Welcome to the Jungle (company pages)",
}

# ---------------------------------------------------------------------------------------------
# Bad-reputation domains. Any job whose url, apply_url or description link points here is flagged
# with a critical signal and hidden.
#
# Named job portals are added ONLY with a citable public source (regulator action, consumer
# protection warning). As of 2026-12-03 no named portal has been added: none could be verified
# from a reputable source without network access, and the vision forbids guessing. To add one:
#   "example.com": ("pay_to_apply", "FTC case No. X / URL of the warning, date checked"),
BLOCKLIST_PORTALS = {
}

# Domains that are not portals but are, per the FTC job-scam guidance, the channels scams move
# candidates to (messaging apps, anonymous forms, link shorteners hiding the destination).
# An APPLY link on one of these (url / apply_url) is a strong signal; a mention in text is not
# enough on its own (see quality.py, contact-intent rules).
# Source for the category: FTC Consumer Advice "Job Scams" (consumer.ftc.gov/articles/job-scams):
# scammers ask to move the conversation to a messaging app, to pay for training or kits, send fake
# checks, and use reshipping "jobs".
OFFPLATFORM_APPLY_HOSTS = {
    "t.me": "Telegram link as apply channel (FTC: scammers move candidates to messaging apps)",
    "telegram.me": "Telegram link as apply channel (FTC: scammers move candidates to messaging apps)",
    "wa.me": "WhatsApp link as apply channel (FTC: scammers move candidates to messaging apps)",
    "chat.whatsapp.com": "WhatsApp group as apply channel (FTC: scammers move candidates to messaging apps)",
    "api.whatsapp.com": "WhatsApp link as apply channel (FTC: scammers move candidates to messaging apps)",
    "signal.me": "Signal link as apply channel (FTC: scammers move candidates to messaging apps)",
}

# Shorteners hide where an apply link goes. Weak signal only.
SHORTENER_HOSTS = {"bit.ly", "tinyurl.com", "cutt.ly", "is.gd", "rb.gy", "shorturl.at", "t.ly", "ow.ly",
                   "rebrand.ly", "tiny.cc", "s.id"}

# Free personal mailbox domains. "Send your CV to x@gmail.com" instead of the ATS is a signal.
PERSONAL_EMAIL_DOMAINS = {
    "gmail.com", "googlemail.com", "hotmail.com", "hotmail.es", "hotmail.co.uk", "outlook.com",
    "outlook.es", "live.com", "yahoo.com", "yahoo.es", "yahoo.com.br", "yahoo.com.mx", "ymail.com",
    "aol.com", "icloud.com", "proton.me", "protonmail.com", "gmx.com", "gmx.de", "mail.ru",
    "yandex.ru", "bol.com.br", "uol.com.br", "terra.com.br",
}

# Two-level public suffixes common in our data (no network, no full Public Suffix List).
TWO_LEVEL_SUFFIXES = {
    "co.uk", "org.uk", "ac.uk", "com.br", "com.mx", "com.ar", "com.pe", "com.co", "com.cl", "com.uy",
    "com.au", "net.au", "co.nz", "co.za", "co.jp", "co.kr", "com.sg", "com.hk", "com.tr", "co.in",
    "com.cn", "com.tw", "co.il", "com.pl", "com.es", "com.ec", "com.bo", "com.py", "com.ve", "gob.pe",
}

# Reason codes, weights and descriptions. hidden=1 needs score >= HIDE_SCORE with at least two
# distinct codes, or any code in CRITICAL.
SCAM_WEIGHTS = {
    "blocklisted_domain": 100,    # url/apply_url/description link on BLOCKLIST_PORTALS
    "offplatform_apply_link": 60, # url/apply_url itself is a t.me / wa.me link
    "fee_to_apply": 60,           # candidate must pay to apply / register / for training
    "starter_kit": 60,            # buy a kit / equipment to start
    "giftcard_payment": 60,       # buy gift cards, pay with gift cards
    "check_cashing": 60,          # deposit a check and send money on
    "reshipping": 60,             # receive packages at home and re-ship
    "crypto_payment": 40,         # candidate pays / is asked to send crypto
    "offplatform_contact": 35,    # contact / apply via Telegram, WhatsApp, Signal with intent
    "mlm_pattern": 30,            # be your own boss, unlimited income, no experience from home
    "personal_email_contact": 25, # send CV to a gmail/hotmail/outlook address
    "shortener_link": 10,         # apply link through a shortener
    "offsite_domain": 10,         # url host is neither an ATS nor recognisably the company
}
CRITICAL = {"blocklisted_domain"}
HIDE_SCORE = 80
