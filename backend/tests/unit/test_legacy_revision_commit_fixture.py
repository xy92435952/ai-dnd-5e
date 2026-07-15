from types import SimpleNamespace

import pytest


class FakeDb:
    def __init__(self, *, fail_commit: bool = False):
        self.fail_commit = fail_commit
        self.commits = 0
        self.rollbacks = 0

    async def commit(self):
        self.commits += 1
        if self.fail_commit:
            raise RuntimeError("commit failed")

    async def rollback(self):
        self.rollbacks += 1


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("session_changed", "combat_changed", "expected_domain", "expected_revisions"),
    [
        (True, False, "session", (6, 8)),
        (False, True, "combat", (5, 9)),
        (True, True, "both", (6, 9)),
    ],
)
async def test_legacy_revision_adapter_records_selected_domain_after_commit(
    patch_revisioned_commit_for_fake_db,
    session_changed,
    combat_changed,
    expected_domain,
    expected_revisions,
):
    target = SimpleNamespace(commit_revisioned=None)
    spy = patch_revisioned_commit_for_fake_db(target)
    session = SimpleNamespace(session_revision=5, combat_revision=8)
    db = FakeDb()

    stamp = await target.commit_revisioned(
        db,
        session,
        session_changed=session_changed,
        combat_changed=combat_changed,
    )

    assert db.commits == 1
    assert db.rollbacks == 0
    assert (session.session_revision, session.combat_revision) == expected_revisions
    assert (stamp.session_revision, stamp.combat_revision) == expected_revisions
    call = getattr(spy, "calls", [None])[0]
    assert call is not None
    assert call["advance_session"] is session_changed
    assert call["advance_combat"] is combat_changed
    assert call["domain"] == expected_domain
    assert call["committed"] is True
    assert call["rolled_back"] is False


@pytest.mark.asyncio
async def test_legacy_revision_adapter_treats_repeated_commits_as_new_boundaries(
    patch_revisioned_commit_for_fake_db,
):
    target = SimpleNamespace(commit_revisioned=None)
    spy = patch_revisioned_commit_for_fake_db(target)
    session = SimpleNamespace(session_revision=2, combat_revision=3)
    db = FakeDb()

    first = await target.commit_revisioned(
        db,
        session,
        session_changed=False,
        combat_changed=True,
    )
    second = await target.commit_revisioned(
        db,
        session,
        session_changed=False,
        combat_changed=True,
    )

    assert first.combat_revision == 4
    assert second.combat_revision == 5
    assert session.combat_revision == 5
    assert db.commits == 2
    assert len(getattr(spy, "calls", [])) == 2


@pytest.mark.asyncio
async def test_legacy_revision_adapter_rolls_back_and_restores_on_commit_failure(
    patch_revisioned_commit_for_fake_db,
):
    target = SimpleNamespace(commit_revisioned=None)
    spy = patch_revisioned_commit_for_fake_db(target)
    session = SimpleNamespace(session_revision=11, combat_revision=13)
    db = FakeDb(fail_commit=True)

    with pytest.raises(RuntimeError, match="commit failed"):
        await target.commit_revisioned(
            db,
            session,
            session_changed=True,
            combat_changed=True,
        )

    assert (session.session_revision, session.combat_revision) == (11, 13)
    assert db.commits == 1
    assert db.rollbacks == 1
    call = getattr(spy, "calls", [None])[0]
    assert call is not None
    assert call["domain"] == "both"
    assert call["committed"] is False
    assert call["rolled_back"] is True


@pytest.mark.asyncio
async def test_legacy_revision_adapter_rejects_unexpected_domain_flags(
    patch_revisioned_commit_for_fake_db,
):
    target = SimpleNamespace(commit_revisioned=None)
    spy = patch_revisioned_commit_for_fake_db(target)
    spy.expected_domain = "combat"
    session = SimpleNamespace(session_revision=0, combat_revision=0)
    db = FakeDb()

    with pytest.raises(AssertionError, match="expected combat revision domain"):
        await target.commit_revisioned(
            db,
            session,
            session_changed=True,
            combat_changed=False,
        )

    assert db.commits == 0
    assert (session.session_revision, session.combat_revision) == (0, 0)
