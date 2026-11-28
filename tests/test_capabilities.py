"""Capability names, autonomy split, and the supervised-write helper."""

from datetime import timedelta

from id42_work.policy.models import ApprovalGate

from id42_work_github import (
    AUTONOMOUS_CAPABILITIES,
    READ_CAPABILITIES,
    SUPERVISED_CAPABILITIES,
    WRITE_CAPABILITIES,
    __version__,
    capability_specs,
    supervised_write_requirements,
)


def test_nine_capabilities_split_by_side_effect() -> None:
    specs = capability_specs()
    assert len(specs) == 9
    names = tuple(spec.name for spec in specs)
    assert names[0] == "github.repo.get"
    assert names[-1] == "github.label.add"
    reads = {spec.name for spec in specs if not spec.side_effecting}
    writes = {spec.name for spec in specs if spec.side_effecting}
    assert reads == set(READ_CAPABILITIES) == set(AUTONOMOUS_CAPABILITIES)
    assert writes == set(WRITE_CAPABILITIES) == set(SUPERVISED_CAPABILITIES)
    assert reads.isdisjoint(writes)
    assert all(
        spec.params_schema is not None and spec.params_schema["additionalProperties"] is False
        for spec in specs
    )
    assert __version__


def test_supervised_helper_covers_every_write() -> None:
    requirements = supervised_write_requirements(
        "approve:github", reason_required=True, ttl=timedelta(hours=2)
    )
    assert {item.capability for item in requirements} == set(WRITE_CAPABILITIES)
    assert all(item.gate is ApprovalGate.ACTION for item in requirements)
    assert all(item.reviewer_capability == "approve:github" for item in requirements)
    assert all(item.reason_required for item in requirements)
    assert requirements == tuple(sorted(requirements, key=lambda item: item.capability or ""))
