"""Actual PostgreSQL SQL smoke via single-user backend; no server or sockets."""

import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest


MIGRATIONS = Path(__file__).resolve().parents[1] / "modules/character_engine/migrations"
SCHEMA = "mod_character_engine"


@unittest.skipUnless(os.environ.get("VERTEP_CE5_POSTGRES_SINGLE") == "1",
                     "opt in to disposable PostgreSQL single-user SQL")
class StandaloneSQL(unittest.TestCase):
    def test_scoped_receipts_unique_and_rollback(self):
        initdb, postgres = shutil.which("initdb"), shutil.which("postgres")
        if not initdb or not postgres or not hasattr(os, "geteuid") or os.geteuid() == 0:
            self.skipTest("local PostgreSQL binaries and non-root Unix account required")
        with tempfile.TemporaryDirectory(prefix="ce5pg-single-") as work:
            cluster = Path(work) / "data"
            subprocess.run([initdb, "-D", cluster, "--encoding=UTF8", "--no-locale", "--username=ce5local"],
                           check=True, capture_output=True, text=True, timeout=30)

            def single(sql):
                # The two fixed migrations use simple statement terminators, without procedural blocks.
                text = "\n".join(" ".join(i.splitlines()).strip() + ";"
                                 for i in sql.split(";") if i.strip()) + "\n"
                run = subprocess.run([postgres, "--single", "-D", cluster, "postgres"], input=text,
                                     capture_output=True, text=True, timeout=20, check=True)
                return run.stdout, run.stderr

            def migration(name):
                return "\n".join(line for line in (MIGRATIONS / name).read_text(encoding="utf-8").splitlines()
                                 if not line.lstrip().startswith("--"))

            setup = (f"CREATE SCHEMA {SCHEMA};\nSET search_path={SCHEMA};\n"
                     + migration("m001_initial.sql") + "\n" + migration("m002_ce5_turns.sql"))
            _, notes = single(setup)
            self.assertNotIn("ERROR", notes)
            data = f"""SET search_path={SCHEMA};
              INSERT INTO ce5_snapshot (brand_id,character_id,scope_digest,instance_id,timeline_id,
                      principal_id,actor_id,policy_revision,state,budget_day_utc)
              SELECT 'lab-brand','lab-char',repeat(d,64),'lab-instance','lab-timeline','lab-'||d,
                     'lab-actor',1,'{{"traits":{{}},"values":{{}},"preferences":{{}},"relationships":{{}},"applied_events":[]}}'::jsonb,
                     DATE '2030-01-01' FROM (VALUES ('a'),('b')) AS test(d);
              INSERT INTO ce5_turn_receipt (brand_id,character_id,scope_digest,operation_id,
                      expected_revision,result_revision,policy_revision,budget_day_utc,request_digest,result_digest)
              SELECT brand_id,character_id,scope_digest,'shared-op',0,1,1,budget_day_utc,
                     repeat('c',64),repeat('d',64) FROM ce5_snapshot;
              UPDATE ce5_snapshot SET revision=1;
              SELECT CASE WHEN count(*)=2 THEN 'SCOPED_RECEIPTS_PASS' ELSE 'UNEXPECTED_COUNT' END FROM ce5_turn_receipt;
              BEGIN; UPDATE ce5_snapshot SET revision=2; ROLLBACK;
              SELECT CASE WHEN count(*)=2 THEN 'ROLLBACK_PASS' ELSE 'UNEXPECTED_REVISION' END FROM ce5_snapshot WHERE revision=1;"""
            out, notes = single(data)
            self.assertNotIn("ERROR", notes)
            self.assertIn("SCOPED_RECEIPTS_PASS", out)
            self.assertIn("ROLLBACK_PASS", out)
            out, notes = single(f"""SET search_path={SCHEMA};
              INSERT INTO ce5_turn_receipt SELECT * FROM ce5_turn_receipt WHERE scope_digest=repeat('a',64);
              SELECT CASE WHEN count(*)=2 THEN 'REPLAY_UNIQUE_PASS' ELSE 'UNEXPECTED_DUPLICATE' END FROM ce5_turn_receipt;""")
            self.assertIn("duplicate key value violates unique constraint", notes)
            self.assertIn("REPLAY_UNIQUE_PASS", out)
