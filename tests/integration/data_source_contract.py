"""Contract every DataSource must meet. To test a new one, subclass this and provide `source`.

`source` must hold the tables below, with the login denied access to `salaries`:
  customers(id key, plan, usage number, email unique, joined date): 300 rows, 30 without usage,
            plans basic 200, premium 95, trial 5
  salaries: any content
  'odd "name"; --': one row, no primary key
"""
import re

import pytest

from backend.integrations.base import ConnectorError, SamplingNotApproved

ODD = 'odd "name"; --'


class DataSourceContract:
    def test_probe_grants_everything_required(self, source):
        result = source.probe()
        assert result.allows(source.required_permissions), result
        assert "salaries" in next(c.detail for c in result.checks if c.permission == "read_rows")

    def test_lists_tables_and_marks_blocked_ones(self, source):
        assert {t.name: t.readable for t in source.list_tables().tables} == {"customers": True, "salaries": False, ODD: True}

    def test_schema(self, source):
        columns = {c.name: c for c in source.get_schema("customers").columns}
        assert list(columns) == ["id", "plan", "usage", "email", "joined"]
        assert columns["id"].primary_key and not columns["id"].nullable and columns["usage"].nullable

    def test_profile_has_correct_numbers(self, source):
        profile = source.profile("customers")
        columns = {c.name: c for c in profile.columns}
        assert profile.rows == 300 and columns["usage"].nulls == 30 and columns["email"].distinct == 300
        assert columns["plan"].distinct == 3
        assert columns["usage"].mean is not None and columns["joined"].median.startswith("2026")

    def test_profile_never_reveals_single_records(self, source):
        text = source.profile("customers").model_dump_json()
        assert "@" not in text                               # unique values
        assert "trial" not in text                           # shared by only 5 rows
        assert "99999" not in text.replace(".", "")          # the largest value
        small = source.profile(ODD).columns[0]
        assert small.median is None and small.common_values == []

    def test_sampling_needs_approval(self, source):
        source.sampling_approved = False
        with pytest.raises(SamplingNotApproved):
            source.sample("customers")
        source.sampling_approved = True
        assert len(source.sample("customers", 3).rows) == 3
        with pytest.raises(ValueError):
            source.sample("customers", 1000)

    def test_export_is_complete_and_repeatable(self, source, tmp_path):
        for table, rows in (("customers", 300), (ODD, 1)):
            assert source.export(table, tmp_path / "1") == source.export(table, tmp_path / "2") == rows
            assert (tmp_path / "1").read_bytes() == (tmp_path / "2").read_bytes()
            assert len((tmp_path / "1").read_text(encoding="utf-8").splitlines()) == rows + 1

    @pytest.mark.parametrize("table", ["nope", "salaries", "customers; DROP TABLE customers", "pg_catalog.pg_roles"])
    def test_unknown_or_blocked_tables_give_a_clear_error(self, source, tmp_path, table):
        source.sampling_approved = True
        for action in (source.get_schema, source.profile, source.sample, lambda t: source.export(t, tmp_path / "x")):
            with pytest.raises(ConnectorError, match=re.escape(table)):
                action(table)

    def test_describes_its_tools(self, source):
        tools = {t.name: t for t in source.describe()}
        assert {name: t.tier for name, t in tools.items()} == {
            "list_tables": "T0", "get_schema": "T0", "profile": "T0", "sample": "T1"}
        assert all(callable(getattr(source, name)) for name in tools)
        assert all(s["type"] == "object" for t in tools.values() for s in (t.inputSchema, t.outputSchema))
