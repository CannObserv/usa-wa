"""The collision gate's Python half (#378 step 4).

`persons` publishes two entities for one human whenever two seeds mint
separately and nothing reconciles them — 17 such pairs reached power-map before
anyone looked. The merges fixed those; this is what makes the 18th a build
failure instead of a consumer's discovery.

Grouping is by :func:`identity_fold`, the fold the roster↔WSL matcher already
uses, called here rather than restated: a second implementation is what CR 155
consolidated out of `usa_wa_common.names`, and a gate keyed on a private copy of
the fold would drift from the matcher it is meant to backstop.
"""

from __future__ import annotations

import pytest

from usa_wa_adapter_legislature.roster_pdf.coverage import ROSTER_SOURCE_SLUG
from usa_wa_adapter_legislature.roster_pdf.identity import (
    IDENTITY_SPLITS,
    IDENTITY_WIDOW_SPLITS,
    split_folds,
)
from usa_wa_pipeline.conformed.namesakes import (
    COLLISION_COLUMNS,
    DISTINCT_INITIAL_VARIANTS,
    DISTINCT_NAMESAKES,
    INITIAL_VARIANT_COLUMNS,
    KIND_NAMESAKE,
    KIND_WIDOW_SPLIT,
    KIND_YEAR_SPLIT,
    STALE_ENTRY_COLUMNS,
    STALE_NAMESAKE_COLUMNS,
    allowed_folds,
    collision_rows,
    initial_variant_rows,
    stale_initial_variant_entries,
    stale_namesake_entries,
)


def _person(entity_id: str, name_full: str | None, name_source: str | None = "wsl") -> dict:
    return {"entity_id": entity_id, "name_full": name_full, "name_source": name_source}


def test_two_entities_one_fold_is_a_collision() -> None:
    """The defect, in its plainest form: the same name published twice."""
    rows = collision_rows([_person("A", "Patty Murray"), _person("B", "Patty Murray")])
    assert [r["entity_id"] for r in rows] == ["A", "B"]
    assert {r["name_fold"] for r in rows} == {"pattymurray"}


def test_every_colliding_row_is_emitted_not_just_the_loser() -> None:
    """Which id is the survivor is an adjudication, not something a gate may guess.

    The 17 merges went roster → member-id, but that direction came from the
    issue's own reasoning about which side power-map had already resolved. The
    model is the work order; naming only one side would presume the answer.
    """
    rows = collision_rows(
        [_person("A", "John Smith"), _person("B", "John Smith"), _person("C", "John Smith")]
    )
    assert [r["entity_id"] for r in rows] == ["A", "B", "C"]


def test_distinct_names_do_not_collide() -> None:
    assert collision_rows([_person("A", "Patty Murray"), _person("B", "Jack Metcalf")]) == []


def test_the_fold_is_the_matcher_s_not_a_string_compare() -> None:
    """Punctuation, honorifics and quoted nicknames are not identity.

    `E. G. "Pat" Patterson` reached the issue as a pair a consumer matching on
    the name string would miss — one side curly-quoted, the other straight.
    """
    rows = collision_rows(
        [_person("A", 'E. G. "Pat" Patterson'), _person("B", "E. G. “Pat” Patterson")]
    )
    assert len(rows) == 2


def test_a_middle_initial_splits_the_fold() -> None:
    """The gate's known blind spot, stated as a test rather than left to be rediscovered.

    `Stanley Johnson` / `Stanley C. Johnson` and `Gerald "Jerry" Saling` /
    `Gerald L. "Jerry" Saling` were 2 of the 17 and this gate does not see
    either. The fold that would catch them collides 42 groups over the live
    corpus — including `N. B. Atkinson` / `N. P. Atkinson`, which
    `roster_pdf/identity.py` documents as five-ways distinct — so the miss is
    the deliberate half of a trade, not an oversight.
    """
    rows = collision_rows([_person("A", "Stanley Johnson"), _person("B", "Stanley C. Johnson")])
    assert rows == []


def test_an_unnamed_entity_never_collides_with_another() -> None:
    """A null name is the #366 acceptance, not a shared identity.

    Both rows fold to the empty string, which is exactly the shape that would
    group every unnamed entity in the corpus into one giant false collision.
    """
    assert collision_rows([_person("A", None, None), _person("B", None, None)]) == []


def test_an_all_annotation_name_never_collides() -> None:
    """Folds to empty for the same reason a null does, and must be treated the same.

    `persons_unannotated` gates the annotation itself; this is the guard against
    two of them being read as one person on their shared emptiness.
    """
    rows = collision_rows(
        [_person("A", "(Resgnd Dec. 31, 1982)"), _person("B", "(Apntd Dec. 13, 1933)")]
    )
    assert rows == []


@pytest.mark.parametrize(
    ("fold", "name"),
    [("bobmccaslin", "Bob McCaslin"), ("briansullivan", "Brian Sullivan")],
)
def test_an_allowlisted_fold_is_not_reported(fold: str, name: str) -> None:
    """The two WSL-internal namesakes, each verified against the corpus (#378)."""
    assert fold in DISTINCT_NAMESAKES
    assert fold in allowed_folds()
    assert collision_rows([_person("A", name), _person("B", name)]) == []


def test_a_third_entity_on_a_namesake_fold_is_a_collision() -> None:
    """CR 1: an entry adjudicates two people. A third live entity on the fold is a
    duplicate nobody checked, so the entry stops excusing it and every row is reported."""
    rows = collision_rows(
        [_person("A", "Bob McCaslin"), _person("B", "Bob McCaslin"), _person("C", "Bob McCaslin")]
    )
    assert [r["entity_id"] for r in rows] == ["A", "B", "C"]
    assert {r["name_fold"] for r in rows} == {"bobmccaslin"}


def test_the_roster_splits_are_allowed_by_derivation_not_by_copy() -> None:
    """A roster split IS a published collision, by construction.

    `IDENTITY_SPLITS` mints two entities from one fold on purpose. Restating
    those folds here would mean the next split added there breaks the nightly
    until someone edits a second file — so the allowlist reads them.
    """
    assert split_folds() <= allowed_folds()
    assert "elmerejohnston" in allowed_folds()
    rows = collision_rows(
        [_person("A", "Elmer E. Johnston", "roster"), _person("B", "Elmer E. Johnston", "roster")]
    )
    assert rows == []


def test_a_third_entity_on_a_split_fold_is_a_collision() -> None:
    """CR 4: a split adjudicates two people too, one per side. A third live `Tom Brown`
    (a later WSL member, say) is a duplicate the split never settled."""
    rows = collision_rows(
        [
            _person("A", "Tom Brown", "roster"),
            _person("B", "Tom Brown", "roster"),
            _person("C", "Tom Brown", "wsl"),
        ]
    )
    assert [r["entity_id"] for r in rows] == ["A", "B", "C"]


def test_a_widow_split_is_allowed_by_the_same_derivation() -> None:
    """#525: his `Jurie B. Smith` and her `Mrs. Jurie B.(Nettie Luella) Smith` fold alike,
    and the widow table mints them apart on purpose."""
    assert "juriebsmith" in allowed_folds()
    rows = collision_rows(
        [
            _person("A", "Jurie B. Smith", "roster"),
            _person("B", "Mrs. Jurie B.(Nettie Luella) Smith", "roster"),
        ]
    )
    assert rows == []


def test_the_two_allowlists_are_disjoint() -> None:
    """A fold in both is one of them stating something it does not own."""
    assert not (set(DISTINCT_NAMESAKES) & split_folds())


def test_every_namesake_entry_carries_its_evidence() -> None:
    """An allowlist entry is an adjudication; an unexplained one is an amnesty.

    Allowlisting a fold tells the nightly to stop looking at it forever. The
    reason a human checked has to travel with it or the next reader cannot tell
    a verified namesake from a duplicate someone waved through.
    """
    for fold, why in DISTINCT_NAMESAKES.items():
        assert why.strip(), fold
        assert len(why.split()) >= 5, f"{fold}: {why!r} does not state evidence"


def test_columns_lead_with_the_fold() -> None:
    """The grouping key is what a reader sorts the work order by."""
    assert COLLISION_COLUMNS[0] == "name_fold"
    rows = collision_rows([_person("A", "Patty Murray"), _person("B", "Patty Murray")])
    assert list(rows[0]) == COLLISION_COLUMNS


@pytest.mark.parametrize("missing", ["name_full", "entity_id"])
def test_a_row_missing_a_required_key_is_a_loud_failure(missing: str) -> None:
    """Silently skipping a malformed row would make the gate under-report."""
    row = _person("A", "Patty Murray")
    del row[missing]
    with pytest.raises(KeyError):
        collision_rows([row])


# --- #383: the initial-variant probe — the pairs the fold cannot see ---------


def _key(entity_id: str, natural_key: str, merged_into: str | None = None) -> dict:
    return {
        "entity_id": entity_id,
        "natural_key": natural_key,
        "key_namespace": natural_key.split(":", 1)[0],
        "merged_into": merged_into,
    }


def _roster(entity_id: str, key: str) -> dict:
    return _key(entity_id, f"{ROSTER_SOURCE_SLUG}:{key}")


def _wsl(entity_id: str, member_id: str) -> dict:
    return _key(entity_id, f"usa_wa_legislature:{member_id}")


def test_a_middle_initial_variant_across_namespaces_is_reported() -> None:
    """The blind spot `test_a_middle_initial_splits_the_fold` documents, now caught.

    `Stanley Johnson` (WSL) against a roster-only `Stanley C. Johnson`: two folds,
    so the collision gate never groups them; this probe pairs them on surname plus
    a compatible first given name.
    """
    rows = initial_variant_rows(
        [_person("W", "Stanley Johnson"), _person("R", "Stanley C. Johnson", "roster")],
        [_wsl("W", "9001"), _roster("R", "stanleycjohnson:1977")],
    )
    assert len(rows) == 1
    row = rows[0]
    assert (row["keyed_entity_id"], row["roster_entity_id"]) == ("W", "R")
    assert row["surname"] == "johnson"
    assert row["roster_keys"] == f"{ROSTER_SOURCE_SLUG}:stanleycjohnson:1977"
    assert row["keyed_keys"] == "usa_wa_legislature:9001"
    assert list(row) == INITIAL_VARIANT_COLUMNS


@pytest.mark.parametrize(
    ("keyed", "roster"),
    [("Ann Anderson", "A. H. Anderson"), ("A. Anderson", "Ann H. Anderson")],
)
def test_a_first_initial_matches_either_way_round(keyed: str, roster: str) -> None:
    rows = initial_variant_rows(
        [_person("W", keyed), _person("R", roster, "roster")],
        [_wsl("W", "6"), _roster("R", "x:1891")],
    )
    assert len(rows) == 1


def test_an_incompatible_first_given_name_is_not_a_pair() -> None:
    rows = initial_variant_rows(
        [_person("W", "Ann Anderson"), _person("R", "Bob Anderson", "roster")],
        [_wsl("W", "6"), _roster("R", "bobanderson:1891")],
    )
    assert rows == []


def test_a_shared_fold_is_the_collision_gate_s_not_this_one() -> None:
    """Same fold is `collision_rows`' finding; reporting it twice splits one decision."""
    rows = initial_variant_rows(
        [_person("W", "Patty Murray"), _person("R", "Patty Murray", "roster")],
        [_wsl("W", "1"), _roster("R", "pattymurray:1989")],
    )
    assert rows == []


def test_two_roster_only_entities_are_not_a_pair() -> None:
    """Both pre-floor, minted by one resolver: `N. B.` / `N. P. Atkinson` are its business,
    and the 42-group trade in the module docstring is why the probe stays cross-namespace."""
    rows = initial_variant_rows(
        [_person("A", "N. B. Atkinson", "roster"), _person("B", "N. Atkinson", "roster")],
        [_roster("A", "nbatkinson:1889"), _roster("B", "natkinson:1895")],
    )
    assert rows == []


def test_two_keyed_entities_are_not_a_pair() -> None:
    rows = initial_variant_rows(
        [_person("A", "Brian Sullivan"), _person("B", "Brian J. Sullivan")],
        [_wsl("A", "2132"), _wsl("B", "7240")],
    )
    assert rows == []


def test_a_roster_key_on_a_keyed_entity_does_not_make_it_roster_only() -> None:
    """`Adam Smith` carries WSL 402 AND `adamsmith:1991`: keyed, not roster-only."""
    rows = initial_variant_rows(
        [_person("W", "Adam Smith"), _person("R", "A. B. Smith", "roster")],
        [_wsl("W", "402"), _roster("W", "adamsmith:1991"), _roster("R", "absmith:1915")],
    )
    assert len(rows) == 1
    assert rows[0]["keyed_keys"] == (f"usa_wa_legislature:402 {ROSTER_SOURCE_SLUG}:adamsmith:1991")


def test_a_merged_key_does_not_count_toward_its_entity() -> None:
    """A tombstoned key re-points; it says nothing about the live entity's namespaces."""
    rows = initial_variant_rows(
        [_person("W", "Ann Anderson"), _person("R", "A. H. Anderson", "roster")],
        [
            _wsl("W", "9006"),
            _roster("R", "ahanderson:1890"),
            _key("R", "usa_wa_legislature:77", merged_into="W"),
        ],
    )
    assert len(rows) == 1


def test_an_unnamed_or_one_token_entity_is_never_paired() -> None:
    rows = initial_variant_rows(
        [_person("W", None), _person("V", "Anderson"), _person("R", "A. Anderson", "roster")],
        [_wsl("W", "1"), _wsl("V", "2"), _roster("R", "aanderson:1891")],
    )
    assert rows == []


def test_an_adjudicated_pair_is_not_reported() -> None:
    """Any key of one side with any key of the other names the entry."""
    keyed_key, roster_key = "usa_wa_legislature:402", f"{ROSTER_SOURCE_SLUG}:aasmith:1915"
    assert frozenset({keyed_key, roster_key}) in DISTINCT_INITIAL_VARIANTS
    rows = initial_variant_rows(
        [_person("W", "Adam Smith"), _person("R", "A. A. Smith", "roster")],
        [
            _key("W", keyed_key),
            _key("W", "wa_legislature_member_id:402"),
            _key("R", roster_key),
        ],
    )
    assert rows == []


def test_rows_sort_into_the_pairs_a_reviewer_reads() -> None:
    rows = initial_variant_rows(
        [
            _person("W2", "John Smith"),
            _person("W1", "Ann Anderson"),
            _person("R2", "John B. Smith", "roster"),
            _person("R1", "A. W. Anderson", "roster"),
        ],
        [_wsl("W2", "8"), _wsl("W1", "9"), _roster("R2", "jbs:1893"), _roster("R1", "awa:1907")],
    )
    assert [(r["keyed_entity_id"], r["roster_entity_id"]) for r in rows] == [
        ("W1", "R1"),
        ("W2", "R2"),
    ]


def test_the_owner_adjudicated_nineteen() -> None:
    """#383 phase 1, signed off 2026-11-30: 19 pairs, all distinct, none merged."""
    assert len(DISTINCT_INITIAL_VARIANTS) == 19


def test_every_initial_variant_entry_is_one_roster_key_and_one_keyed_key() -> None:
    """The pair's two halves: a roster-only namesake against a WSL/PDC-keyed person.

    A typo here would not fail the probe, it would silently allowlist nothing and
    leave the real pair red, or worse match a pair no one adjudicated.
    """
    for pair in DISTINCT_INITIAL_VARIANTS:
        assert len(pair) == 2, pair
        roster = [k for k in pair if k.startswith(f"{ROSTER_SOURCE_SLUG}:")]
        keyed = [k for k in pair if not k.startswith(f"{ROSTER_SOURCE_SLUG}:")]
        assert len(roster) == 1 and len(keyed) == 1, pair
        assert keyed[0].startswith(("usa_wa_legislature:", "wa_pdc:")), pair


def test_every_initial_variant_entry_carries_its_evidence() -> None:
    """Same contract as `DISTINCT_NAMESAKES`: an unexplained entry is an amnesty."""
    for pair, why in DISTINCT_INITIAL_VARIANTS.items():
        assert len(why.split()) >= 5, f"{sorted(pair)}: {why!r} does not state evidence"


@pytest.mark.parametrize("missing", ["name_full", "entity_id"])
def test_a_person_missing_a_required_key_fails_the_probe_loudly(missing: str) -> None:
    row = _person("A", "Ann Anderson")
    del row[missing]
    with pytest.raises(KeyError):
        initial_variant_rows([row], [_wsl("A", "6")])


def test_an_entity_with_no_live_key_is_never_paired() -> None:
    """No key, no namespace: neither roster-only nor keyed, so never half of a pair."""
    rows = initial_variant_rows(
        [_person("W", "Ann Anderson"), _person("R", "A. H. Anderson", "roster")],
        [_wsl("W", "9006"), _key("R", f"{ROSTER_SOURCE_SLUG}:ahanderson:1890", merged_into="W")],
    )
    assert rows == []


def test_a_generational_suffix_is_not_the_surname() -> None:
    """CR 1: `Albert A. Kelly, Jr` is a Kelly; reading `jr` as his surname hides the pair."""
    rows = initial_variant_rows(
        [_person("W", "Albert Kelly"), _person("R", "Albert A. Kelly, Jr", "roster")],
        [_wsl("W", "9100"), _roster("R", "albertakellyjr:1951")],
    )
    assert [r["surname"] for r in rows] == ["kelly"]


def test_two_unrelated_juniors_are_not_a_pair() -> None:
    """CR 1: a shared `Jr` is not a shared surname."""
    rows = initial_variant_rows(
        [_person("W", "Arthur Jones, Jr"), _person("R", "A. B. Smith, Jr.", "roster")],
        [_wsl("W", "9101"), _roster("R", "absmithjr:1911")],
    )
    assert rows == []


def test_each_side_s_keys_are_sorted_whatever_the_crosswalk_order() -> None:
    """CR 2: dbt hands the crosswalk over in no promised order; the work order must not care."""
    persons = [_person("W", "Adam Smith"), _person("R", "A. B. Smith", "roster")]
    keys = [_wsl("W", "402"), _key("W", "wa_legislature_member_id:402"), _roster("R", "x:1915")]
    forward = initial_variant_rows(persons, keys)
    backward = initial_variant_rows(persons, list(reversed(keys)))
    assert forward == backward
    assert forward[0]["keyed_keys"] == "usa_wa_legislature:402 wa_legislature_member_id:402"


def test_pairs_with_the_same_names_sort_by_entity_id() -> None:
    """CR 2: two pairs printing identical names still come out in one order."""
    persons = [
        _person("W", "John Smith"),
        _person("R2", "J. B. Smith", "roster"),
        _person("R1", "J. B. Smith", "roster"),
    ]
    keys = [_wsl("W", "1"), _roster("R2", "jbsmith:1911"), _roster("R1", "jbsmith:1893")]
    forward = initial_variant_rows(persons, keys)
    assert [r["roster_entity_id"] for r in forward] == ["R1", "R2"]
    assert initial_variant_rows(list(reversed(persons)), keys) == forward


# --- CR 6: an entry whose pair stops being live is stale ---------------------

_ADAM = ("usa_wa_legislature:402", f"{ROSTER_SOURCE_SLUG}:aasmith:1915")


def _adam_smith_pair(roster_merged: bool = False, roster_name: str = "A. A. Smith") -> tuple:
    persons = [_person("W", "Adam Smith"), _person("R", roster_name, "roster")]
    crosswalk = [
        _key("W", _ADAM[0]),
        _key("R", _ADAM[1], merged_into="W" if roster_merged else None),
    ]
    return persons, crosswalk


def test_a_live_adjudicated_pair_is_not_stale() -> None:
    persons, crosswalk = _adam_smith_pair()
    stale = stale_initial_variant_entries(persons, crosswalk)
    assert (_ADAM[0], _ADAM[1]) not in {(r["keyed_key"], r["roster_key"]) for r in stale}


def test_an_entry_whose_roster_side_was_merged_is_stale() -> None:
    """A later `adjudicate merge` tombstones the key: the entry now names nobody."""
    persons, crosswalk = _adam_smith_pair(roster_merged=True)
    stale = stale_initial_variant_entries(persons, crosswalk)
    assert (_ADAM[0], _ADAM[1]) in {(r["keyed_key"], r["roster_key"]) for r in stale}


def test_an_entry_the_rule_no_longer_pairs_is_stale() -> None:
    """A corrected name can take a pair out of the rule; the entry then excuses nothing."""
    persons, crosswalk = _adam_smith_pair(roster_name="B. A. Smith")
    stale = stale_initial_variant_entries(persons, crosswalk)
    assert (_ADAM[0], _ADAM[1]) in {(r["keyed_key"], r["roster_key"]) for r in stale}


def test_on_an_empty_corpus_every_entry_is_stale_sorted_with_its_evidence() -> None:
    """Why the dbt test is not judged in the hermetic build: all 19 would read stale."""
    stale = stale_initial_variant_entries([], [])
    assert len(stale) == len(DISTINCT_INITIAL_VARIANTS)
    assert list(stale[0]) == STALE_ENTRY_COLUMNS
    assert stale == sorted(stale, key=lambda r: (r["keyed_key"], r["roster_key"]))
    assert all(r["roster_key"].startswith(f"{ROSTER_SOURCE_SLUG}:") for r in stale)
    assert all(len(r["evidence"].split()) >= 5 for r in stale)


def test_a_crosswalk_row_missing_merged_into_fails_loudly() -> None:
    """CR 8: a missing tombstone column must not read as a live key."""
    row = _wsl("W", "9006")
    del row["merged_into"]
    with pytest.raises(KeyError):
        initial_variant_rows([_person("W", "Ann Anderson")], [row])


# --- #637: a namesake entry whose fold stops being shared is stale -----------


def _mccaslins(*names: str) -> list[dict]:
    return [_person(f"E{i}", name) for i, name in enumerate(names)]


def _stale_folds(persons: list[dict]) -> dict[str, int]:
    return {r["name_fold"]: r["live_entities"] for r in stale_namesake_entries(persons)}


def _stale_rows(persons: list[dict]) -> dict[str, dict]:
    return {r["name_fold"]: r for r in stale_namesake_entries(persons)}


def test_a_namesake_fold_two_live_entities_share_is_not_stale() -> None:
    """Today's shape: father and son, two live entities, one fold."""
    assert "bobmccaslin" not in _stale_folds(_mccaslins("Bob McCaslin", "Bob McCaslin"))


def test_a_namesake_fold_one_live_entity_holds_is_stale() -> None:
    """A later merge leaves one entity on the fold: the entry now excuses only a
    future twin nobody checked, which is the rot the entry must report."""
    assert _stale_folds(_mccaslins("Bob McCaslin"))["bobmccaslin"] == 1


def test_a_corrected_name_takes_its_entity_off_the_fold() -> None:
    """Shared is by `identity_fold`, as the collision gate groups: a renamed side counts
    toward its new fold, not the entry's."""
    assert _stale_folds(_mccaslins("Bob McCaslin", "Robert McCaslin"))["bobmccaslin"] == 1


def test_more_than_two_live_entities_still_share_the_fold() -> None:
    """Not stale: a third entity is the collision gate's to report, at error (CR 1)."""
    folds = _stale_folds(_mccaslins("Bob McCaslin", "Bob McCaslin", "Bob McCaslin"))
    assert "bobmccaslin" not in folds


def test_an_unnamed_entity_never_counts_toward_a_fold() -> None:
    assert (
        _stale_folds([_person("A", "Bob McCaslin"), _person("B", None, None)])["bobmccaslin"] == 1
    )


def test_a_split_fold_is_judged_on_its_roster_named_entities() -> None:
    """#663, reversing #637 Q1's exclusion: a split adjudicates two people too, so it is
    stale below two. Q1's reason still governs the fix: the entry drives what the resolver
    mints, so its row says re-adjudicate, never remove. Both of a split's people publish
    the roster's name (`persons` survivorship), so that is who counts."""
    row = _stale_rows([_person("R", "Tom Brown", "roster")])["tombrown"]
    assert row["kind"] == KIND_YEAR_SPLIT
    assert row["live_entities"] == 1
    assert "re-adjudicate IDENTITY_SPLITS" in row["evidence"]
    assert "1937" in row["evidence"]


def test_every_live_split_fold_two_roster_named_entities_share_is_not_stale() -> None:
    """Today's shape on the 12-02 build: each split fold, two roster-named entities."""
    persons = [
        _person(f"{fold}{i}", name, "roster")
        for fold, name in (
            ("J", "Elmer E. Johnston"),
            ("B", "Tom Brown"),
            ("S", "Jurie B. Smith"),
        )
        for i in range(2)
    ]
    assert not split_folds() & set(_stale_folds(persons))


def test_a_widow_split_reduced_to_one_entity_names_its_own_table() -> None:
    row = _stale_rows([_person("S", "Jurie B. Smith", "roster")])["juriebsmith"]
    assert row["kind"] == KIND_WIDOW_SPLIT
    assert "re-adjudicate IDENTITY_WIDOW_SPLITS" in row["evidence"]


def test_a_stranger_on_a_merged_split_fold_is_not_excused_silently() -> None:
    """#663 acceptance: a later merge leaves the split one entity, and a WSL `Tom Brown`
    minted elsewhere makes two live. The collision gate excuses exactly two on an allowed
    fold, so it is the STALE WARN that fires: the stranger is not one of the split's
    roster-named people, so the split still counts one."""
    persons = [_person("R", "Tom Brown", "roster"), _person("W", "Tom Brown", "wsl")]
    assert collision_rows(persons) == []
    assert _stale_folds(persons)["tombrown"] == 1


def test_a_namesake_fold_counts_every_live_entity_whatever_its_name_source() -> None:
    """The roster-named count is the splits' alone: `bobmccaslin` publishes one roster-named
    and one WSL-named entity by design, and is not stale."""
    persons = [_person("R", "Bob McCaslin", "roster"), _person("W", "Bob McCaslin", "wsl")]
    assert "bobmccaslin" not in _stale_folds(persons)


def test_on_an_empty_corpus_every_allowed_fold_is_stale_sorted_with_its_evidence() -> None:
    """Why the dbt test is not judged in the hermetic build: all five would read stale."""
    stale = stale_namesake_entries([])
    assert list(stale[0]) == STALE_NAMESAKE_COLUMNS
    assert [r["name_fold"] for r in stale] == sorted(allowed_folds())
    assert all(r["live_entities"] == 0 for r in stale)
    kinds = {r["name_fold"]: r["kind"] for r in stale}
    assert kinds == {
        **dict.fromkeys(DISTINCT_NAMESAKES, KIND_NAMESAKE),
        **dict.fromkeys(IDENTITY_SPLITS, KIND_YEAR_SPLIT),
        **dict.fromkeys(IDENTITY_WIDOW_SPLITS, KIND_WIDOW_SPLIT),
    }
    evidence = {r["name_fold"]: r["evidence"] for r in stale}
    assert {f: evidence[f] for f in DISTINCT_NAMESAKES} == DISTINCT_NAMESAKES


def test_a_person_missing_its_name_fails_the_stale_check_loudly() -> None:
    with pytest.raises(KeyError):
        stale_namesake_entries([{"entity_id": "A"}])
