"""Invoke the iPhone reviewer on an exact change diff and validate its reply.

This is an explicit caller-owned operation. It does not fetch GitHub data, persist
or sign evidence, dispatch work, or grant authority.
"""
from __future__ import annotations

from typing import Any

from core.iphone_risk_assessment import (
    IPhoneRiskAssessmentError,
    build_risk_assessment_prompt,
    diff_sha256,
    parse_risk_assessment,
)


def assess_change_with_iphone(
    *,
    client: Any,
    task_id: str,
    base_sha: str,
    diff: str,
    acceptance_criteria: str = "",
) -> dict[str, Any]:
    """Send the exact diff to iPhone and return only a validated advisory result."""
    if client is None:
        raise IPhoneRiskAssessmentError("iphone_model_unavailable")
    prompt = build_risk_assessment_prompt(
        task_id=task_id,
        base_sha=base_sha,
        diff=diff,
        acceptance_criteria=acceptance_criteria,
    )
    expected_digest = diff_sha256(diff)
    try:
        response = client.chat.completions.create(
            model=client.model,
            messages=[
                {"role": "system", "content": "You are an independent, non-authorizing code-risk reviewer. Return the required JSON only."},
                {"role": "user", "content": prompt},
            ],
            temperature=0.0,
            max_tokens=1200,
        )
        response_text = response.choices[0].message.content
    except Exception as exc:
        # Do not leak credentials, endpoint details, or prompt contents.
        raise IPhoneRiskAssessmentError(
            f"iphone_assessment_request_failed:{type(exc).__name__}"
        ) from None
    return parse_risk_assessment(
        response_text,
        expected_task_id=task_id,
        expected_base_sha=base_sha,
        expected_diff_sha256=expected_digest,
    )


__all__ = ["assess_change_with_iphone"]
