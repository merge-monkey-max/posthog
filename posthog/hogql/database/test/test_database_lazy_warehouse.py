from posthog.test.base import BaseTest

from parameterized import parameterized

from posthog.hogql.context import HogQLContext
from posthog.hogql.database.database import Database
from posthog.hogql.database.models import TableNode
from posthog.hogql.modifiers import create_default_modifiers_for_team
from posthog.hogql.parser import parse_select
from posthog.hogql.printer import prepare_and_print_ast

from products.data_modeling.backend.models.datawarehouse_saved_query import DataWarehouseSavedQuery
from products.data_tools.backend.models.join import DataWarehouseJoin
from products.data_warehouse.backend.types import ExternalDataSourceType
from products.warehouse_sources.backend.models.credential import DataWarehouseCredential
from products.warehouse_sources.backend.models.external_data_source import ExternalDataSource
from products.warehouse_sources.backend.models.table import DataWarehouseTable

N_TABLES = 6

COLUMNS = {
    "id": {"hogql": "StringDatabaseField", "clickhouse": "Nullable(String)", "schema_valid": True},
    "name": {"hogql": "StringDatabaseField", "clickhouse": "Nullable(String)", "schema_valid": True},
    "other_id": {"hogql": "StringDatabaseField", "clickhouse": "Nullable(String)", "schema_valid": True},
}


class TestLazyWarehouseBuild(BaseTest):
    def setUp(self):
        super().setUp()
        credential = DataWarehouseCredential.objects.create(team=self.team, access_key="k", access_secret="s")
        source = ExternalDataSource.objects.create(
            team=self.team,
            source_id="src",
            status=ExternalDataSource.Status.COMPLETED,
            source_type=ExternalDataSourceType.POSTGRES,
        )
        for i in range(N_TABLES):
            DataWarehouseTable.objects.create(
                name=f"table_{i}",
                format="Parquet",
                team=self.team,
                external_data_source=source,
                credential=credential,
                url_pattern=f"s3://bucket/table_{i}/*",
                columns=COLUMNS,
            )
        # A self-managed table (no source) and a saved-query view.
        DataWarehouseTable.objects.create(
            name="self_managed",
            format="Parquet",
            team=self.team,
            credential=credential,
            url_pattern="s3://bucket/self/*",
            columns=COLUMNS,
        )
        DataWarehouseSavedQuery.objects.create(
            team=self.team,
            name="my_view",
            query={"query": "SELECT id FROM table_0"},
            columns={"id": {"hogql": "StringDatabaseField", "clickhouse": "String"}},
        )
        # A join from table_0 to table_1.
        DataWarehouseJoin.objects.create(
            team=self.team,
            source_table_name="table_0",
            source_table_key="other_id",
            joining_table_name="table_1",
            joining_table_key="id",
            field_name="joined_table_1",
        )

    def _build(self, *, lazy: bool) -> Database:
        sources = Database._fetch_sources(team=self.team)
        return Database._build_from_sources(sources, lazy_warehouse_tables=lazy)

    def _sql(self, db: Database, query: str) -> str:
        context = HogQLContext(
            team_id=self.team.pk,
            enable_select_queries=True,
            database=db,
            modifiers=create_default_modifiers_for_team(self.team),
        )
        printed, _ = prepare_and_print_ast(parse_select(query), context, dialect="clickhouse")
        return printed

    @staticmethod
    def _built_warehouse_count(db: Database) -> int:
        count = 0

        def walk(node: TableNode) -> None:
            nonlocal count
            if node._table_factory is not None and node.table is not None:
                count += 1
            for child in node.children.values():
                walk(child)

        walk(db.tables)
        return count

    @parameterized.expand(
        [
            ("select_star", "SELECT * FROM table_0"),
            ("select_field", "SELECT id, name FROM table_0"),
            ("bare_and_other", "SELECT id FROM table_3"),
            ("self_managed", "SELECT id FROM self_managed"),
            ("view", "SELECT id FROM my_view"),
            ("join", "SELECT id, joined_table_1.id FROM table_0"),
            ("multi_table", "SELECT a.id FROM table_0 AS a CROSS JOIN table_2 AS b"),
        ]
    )
    def test_lazy_resolves_identically_to_eager(self, _name: str, query: str) -> None:
        eager = self._sql(self._build(lazy=False), query)
        lazy = self._sql(self._build(lazy=True), query)
        assert lazy == eager, f"lazy != eager for {query!r}\nlazy:  {lazy}\neager: {eager}"

    def test_eager_builds_every_table(self) -> None:
        db = self._build(lazy=False)
        # All external warehouse tables are drained (bare + dotted nodes per table).
        assert self._built_warehouse_count(db) >= N_TABLES

    def test_lazy_builds_only_referenced_tables(self) -> None:
        db = self._build(lazy=True)
        assert self._built_warehouse_count(db) == 0  # nothing built until a query references it

        self._sql(db, "SELECT id FROM table_0")
        after_one = self._built_warehouse_count(db)
        # table_0 (its bare + dotted node share one object, so 1-2 nodes), far fewer than all tables.
        assert 0 < after_one < N_TABLES, after_one

    def _view_node(self, db: Database) -> TableNode:
        node = db.tables.children["my_view"]
        assert node._table_factory is not None  # registered as a deferred stub, not an eager build
        return node

    def test_lazy_defers_view_until_referenced(self) -> None:
        db = self._build(lazy=True)
        assert self._view_node(db).table is None  # view not built at build time

        self._sql(db, "SELECT id FROM table_0")
        assert self._view_node(db).table is None  # nor when an unrelated table is queried

        self._sql(db, "SELECT id FROM my_view")
        assert self._view_node(db).table is not None  # built only once a query references it
