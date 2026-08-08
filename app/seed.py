"""Authoritative NP MediConnect knowledge, seeded at first boot.

Every statement here comes from NP MediConnect's own published content. This is
the ground truth the assistant is allowed to assert; anything outside it must be
escalated rather than invented.
"""
from __future__ import annotations

SEED_DOCUMENTS: list[dict] = [
    {
        "ref": "about",
        "title": "About NP MediConnect",
        "metadata": {"category": "about"},
        "content": """# About NP MediConnect

NP MediConnect is a medical tourism facilitation service that connects international and
Indian patients with expert doctors and accredited hospitals in India.

We support patients through every step of their medical journey in India - from expert
doctor opinions and hospital selection to treatment coordination and recovery support.

# Our team

Our team includes experienced specialist doctors across leading hospitals, verified and
accredited hospital partners, dedicated patient care coordinators, and end-to-end medical
travel and treatment assistance.

# Positioning

Affordable world-class medical treatment in India, connecting international patients with
expert doctors and accredited hospitals.

# Disclaimer

NP MediConnect facilitates medical care coordination and does not provide medical advice,
diagnosis, or treatment.
""",
    },
    {
        "ref": "services",
        "title": "NP MediConnect Services",
        "metadata": {"category": "services"},
        "content": """# Medical Opinions

Expert medical opinions and consultations from experienced specialists across leading
hospitals in India.

# Treatment Planning

Transparent treatment cost estimates, hospital selection support, and end-to-end
coordination with doctors and medical teams.

# Patient Support

Airport pickup, accommodation assistance, local transport, and post-treatment follow-up
care to ensure a comfortable medical journey.
""",
    },
    {
        "ref": "how-it-works",
        "title": "How It Works - The 4 Step Process",
        "metadata": {"category": "process"},
        "content": """# Step 1 - Share your details

Share the patient name, country, treatment required, and medical reports via WhatsApp or
the contact form.

# Step 2 - Receive your plan

Receive a personalised treatment cost estimate and hospital options within 12 to 24 hours,
completely free.

# Step 3 - Travel and get treated

Our care manager greets you at the airport, arranges your stay, and coordinates all
hospital appointments and follow-up care.

# Step 4 - Recovery

Full recovery support after treatment, including post-treatment follow-up care.
""",
    },
    {
        "ref": "costs",
        "title": "Treatment Costs in India",
        "metadata": {"category": "cost"},
        "content": """# Cost advantage

Treatment costs in India are typically 60 to 80 percent lower than in the USA, UK, or the
Middle East.

# Worked example

Heart bypass surgery costs around 5,000 to 8,000 US dollars in India, versus 70,000 US
dollars or more in the United States.

# What the estimate covers

We provide a transparent, all-inclusive cost estimate before travel, covering doctor fees,
hospital stay, and support services. The estimate is provided free of charge, typically
within 12 to 24 hours of receiving the patient's details and medical reports.

# Important

Costs published here are the examples NP MediConnect publishes. A patient's actual
estimate depends on their diagnosis, the hospital selected, and the treatment plan agreed
with the treating doctor. The care team confirms every figure in writing before travel.
""",
    },
    {
        "ref": "medical-visa",
        "title": "Medical Visa and Travel Documents",
        "metadata": {"category": "visa"},
        "content": """# Which visa is required

Most international patients require a Medical Visa (MV). A companion travelling with the
patient usually requires a Medical Attendant Visa.

# How NP MediConnect helps

NP MediConnect helps you obtain a Medical Visa invitation letter from the hospital. That
invitation letter is the document the visa application is built around.

# Processing time

Indian medical visas are typically issued within 2 to 5 working days once you have the
hospital invitation letter.

# Sequence

Share reports, receive the treatment plan and cost estimate, receive the hospital
invitation letter, then apply for the medical visa.
""",
    },
    {
        "ref": "contact",
        "title": "Contact NP MediConnect",
        "metadata": {"category": "contact"},
        "content": """# Phone and WhatsApp

+91-9666111097, available 24 hours a day, 7 days a week.

# Email

support@npmediconnect.com

# Website

https://www.npmediconnect.com/

# What to send

Patient name, country, treatment required, and medical reports. The team responds with a
personalised cost estimate and hospital options within 12 to 24 hours, free of charge.
""",
    },
    {
        "ref": "testimonials",
        "title": "Patient Testimonials",
        "metadata": {"category": "testimonials"},
        "content": """# David - kidney transplant

NP MediConnect arranged a kidney transplant at a top hospital at a much lower cost,
including stay and local transport. David described the support as reliable, transparent,
and stress-free.

# Vinod - cardiac bypass surgery

NP MediConnect managed the hospital stay, local transport, and the entire coordination for
Vinod's cardiac bypass surgery. He described the experience as smooth and worry-free.
""",
    },
    {
        "ref": "patient-support",
        "title": "Patient Support and Logistics",
        "metadata": {"category": "support"},
        "content": """# On arrival

A care manager greets the patient at the airport.

# Stay

NP MediConnect arranges accommodation for the patient and accompanying family.

# Getting around

Local transport is arranged for hospital appointments and daily needs.

# During treatment

The care manager coordinates all hospital appointments with the doctors and medical teams.

# After treatment

Post-treatment follow-up care and full recovery support.
""",
    },
    {
        "ref": "scope-and-limits",
        "title": "What NP MediConnect Can and Cannot Do",
        "metadata": {"category": "policy"},
        "content": """# What we do

NP MediConnect facilitates medical care coordination: expert medical opinions, treatment
planning, transparent cost estimates, hospital selection support, medical visa invitation
letters, airport pickup, accommodation, local transport, and post-treatment follow-up.

# What we do not do

NP MediConnect does not provide medical advice, diagnosis, or treatment. Clinical decisions
are made by the treating doctor after reviewing the patient's reports.

# Emergencies

NP MediConnect is not an emergency service. A patient with an urgent or life-threatening
condition should contact local emergency services or go to the nearest hospital
immediately.
""",
    },
]
