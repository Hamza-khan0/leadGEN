from ..openai_structured import RetryExtraction
from .contracts import EvidenceReference
from .store import LeadAgentClaim


def lead_context(claim: LeadAgentClaim) -> dict:
    observations = []
    for sequence, row in claim.observations.items():
        observations.append({
            "observation_sequence": sequence,
            "name": row.name[:250],
            "location": row.location[:250] if row.location else None,
            "observed_at": row.observed_at.isoformat(),
            "public_contact_detected": {
                "website": bool(row.website), "email": bool(row.business_email), "phone": bool(row.business_phone),
            },
            "evidence": [text[:400] for text in row.evidence[:3]],
        })
    return {
        "lead": {"name": claim.lead.name[:250], "location": claim.lead.location},
        "campaign": {
            "business_type": claim.campaign.business_type[:500],
            "locations": [location[:250] for location in claim.campaign.locations[:12]],
            "lead_criteria": [criterion[:500] for criterion in claim.campaign.lead_criteria[:16]],
            "additional_requirements": [item[:500] for item in claim.campaign.additional_requirements[:12]],
        },
        "observations": observations,
    }


def resolve_citations(claim: LeadAgentClaim, sequences: list[int], agent: str) -> list[EvidenceReference]:
    if any(sequence not in claim.observations for sequence in sequences):
        raise RetryExtraction(f"invalid_{agent}_citations")
    return [
        EvidenceReference(observation_sequence=sequence, source_url=claim.observations[sequence].source_url)
        for sequence in sequences
    ]
