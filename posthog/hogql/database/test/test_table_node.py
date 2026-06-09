import pytest

from posthog.hogql.database.models import FieldOrTable, StringDatabaseField, Table, TableNode
from posthog.hogql.errors import ResolutionError


class _FakeTable(Table):
    fields: dict[str, FieldOrTable] = {}

    def to_printed_hogql(self) -> str:
        return "fake"

    def to_printed_clickhouse(self, context) -> str:
        return "fake"


class TestTableNodeStub:
    def _factory(self, calls: list[int], fields=None):
        def factory() -> FieldOrTable:
            calls.append(1)
            return _FakeTable(fields=dict(fields or {"id": StringDatabaseField(name="id")}))

        return factory

    def test_stub_builds_on_first_get_and_caches(self):
        calls: list[int] = []
        node = TableNode(name="t")
        node._table_factory = self._factory(calls)

        first = node.get()
        second = node.get()

        assert isinstance(first, _FakeTable)
        assert first is second  # cached
        assert len(calls) == 1  # factory ran exactly once

    def test_has_table_true_for_stub_without_building(self):
        calls: list[int] = []
        node = TableNode(name="t")
        node._table_factory = self._factory(calls)

        assert node.has_table() is True
        assert node.has_child([]) is True
        assert calls == []  # not built

    def test_catalog_lists_stub_without_building(self):
        calls: list[int] = []
        root = TableNode(name="root")
        child = TableNode(name="warehouse_table")
        child._table_factory = self._factory(calls)
        root.children["warehouse_table"] = child

        assert root.resolve_all_table_names() == ["warehouse_table"]
        assert root.resolve_visible_table_names() == ["warehouse_table"]
        assert calls == []  # listing never forced a build

    def test_hidden_stub_excluded_from_visible_names(self):
        node = TableNode(name="root")
        child = TableNode(name="secret", hidden=True)
        child._table_factory = self._factory([])
        node.children["secret"] = child

        assert node.resolve_all_table_names() == ["secret"]
        assert node.resolve_visible_table_names() == []

    def test_pending_fields_applied_on_build(self):
        node = TableNode(name="t")
        node._table_factory = self._factory([], fields={"id": StringDatabaseField(name="id")})
        reverse = StringDatabaseField(name="reverse_fk")
        node.add_pending_field("reverse_fk", reverse, override=False)

        built = node.get()
        assert isinstance(built, Table)
        assert built.fields["reverse_fk"] is reverse  # contributed by another table, applied on build

    def test_pending_field_no_override_keeps_existing(self):
        existing = StringDatabaseField(name="id")
        node = TableNode(name="t")
        node._table_factory = self._factory([], fields={"id": existing})
        node.add_pending_field("id", StringDatabaseField(name="other"), override=False)

        built = node.get()
        assert built.fields["id"] is existing  # not overridden

    def test_pending_field_override_replaces_existing(self):
        node = TableNode(name="t")
        node._table_factory = self._factory([], fields={"id": StringDatabaseField(name="id")})
        replacement = StringDatabaseField(name="replacement")
        node.add_pending_field("id", replacement, override=True)

        built = node.get()
        assert built.fields["id"] is replacement

    def test_pending_field_on_already_built_node_applies_directly(self):
        # A node whose table is already materialized (e.g. always-built posthog tables, or a stub that
        # was built earlier in lazy/mixed order) must apply the field now — pending only runs at build.
        built = _FakeTable(fields={"id": StringDatabaseField(name="id")})
        node = TableNode(name="t", table=built)
        reverse = StringDatabaseField(name="reverse_fk")

        node.add_pending_field("reverse_fk", reverse, override=False)

        assert node.table is built
        assert built.fields["reverse_fk"] is reverse
        assert node._pending_fields == []  # not deferred

    def test_pending_field_on_built_node_respects_override(self):
        existing = StringDatabaseField(name="id")
        built = _FakeTable(fields={"id": existing})
        node = TableNode(name="t", table=built)

        node.add_pending_field("id", StringDatabaseField(name="other"), override=False)
        assert built.fields["id"] is existing  # not overridden

        replacement = StringDatabaseField(name="replacement")
        node.add_pending_field("id", replacement, override=True)
        assert built.fields["id"] is replacement  # overridden

    def test_get_without_table_or_factory_raises(self):
        with pytest.raises(ResolutionError):
            TableNode(name="t").get()
