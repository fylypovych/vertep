"""Transactional CE1 instance/package operations; called only after verified grants."""

from __future__ import annotations

import base64
import hashlib
import json
import re
from contextlib import contextmanager
from datetime import datetime, timezone
from decimal import Decimal
from uuid import uuid4

from .api_v1 import APIError, encode
from .ce5_postgres import TurnLedger
from .ce5_support_postgres import SupportLedger, _command
from .ce5_runtime import _scope_key
from .evolution import BASE_RECORD, reduce_proposals
from .goals import GoalLedger
from .memory import Scope
from .package import (MAX_CHARACTER_ARCHIVE_BYTES, CharacterPackage,
                      export_character_package, load_character_package)
from .session_postgres import PostgresSessionHistory
from .sessions import VerifiedInterlocutor
from .simulation import SimulationCheckpoint, SimulationPolicy
from .simulation_runtime import SimulationCommand, SimulationConflict, SimulationScopeNotFound
from .store import Conflict, NotFound

_SCOPE = "brand_id=%s AND character_id=%s AND timeline_id=%s AND instance_id=%s AND owner_id=%s"
_COLS = "brand_id,character_id,timeline_id,instance_id,owner_id"
_KEYS = "%s,%s,%s,%s,%s"
_SIMULATOR = {"advance", "configure_aging"}
_LOCAL_MUTATIONS = {"create_instance", "initialize", "create_conversation", "update_profile",
                    "cancel_operation"} | _SIMULATOR
_OPERATIONS = {"create_turn", "reflect", "list_memories",
               "approve_profile", "delete_instance"}
_PAGE = 50
_MAX_PACKAGE = MAX_CHARACTER_ARCHIVE_BYTES


class Store:
    def __init__(self, connect, *, now=None, operation=None):
        self.connect = connect
        self.now = now or (lambda: datetime.now(timezone.utc))
        # Live dispatch/approval/retention require their own authorized adapters.
        self.operation = operation

    @contextmanager
    def _tx(self):
        cn = self.connect()
        try:
            if getattr(cn, "autocommit", False):
                raise RuntimeError("transactional connection required")
            cur = cn.cursor()
            try:
                cur.execute("SET TRANSACTION ISOLATION LEVEL READ COMMITTED")
                cur.execute("SET LOCAL search_path TO mod_character_engine, pg_catalog")
                yield cur
                cn.commit()
            except BaseException:
                cn.rollback()
                raise
            finally:
                cur.close()
        finally:
            cn.close()

    @staticmethod
    def _scope(g):
        return g.brand_id, g.character_id, g.timeline_id, g.instance_id, g.actor_id

    def resolve_export_instance(self, instance, actor, role):
        with self._tx() as cur:
            sql = "SELECT brand_id,character_id,timeline_id,owner_id FROM ce1_instance WHERE instance_id=%s"
            cur.execute(sql if role == "admin" else sql + " AND owner_id=%s",
                        (instance,) if role == "admin" else (instance, actor))
            row = cur.fetchone()
        if row is None:
            raise APIError(404, "not_found")
        return row

    @staticmethod
    def _identity(g):
        return {"character_id": g.character_id, "owner_brand_id": g.brand_id, "timeline_id": g.timeline_id}

    @staticmethod
    def _only(data, optional=(), *, required=()):
        if not set(required) <= data.keys() <= set(required) | set(optional):
            raise APIError(422, "invalid_schema")

    def _check_zip(self, g, value):
        if type(value) is not str or len(value) > 4 * ((_MAX_PACKAGE + 2) // 3):
            raise APIError(422, "invalid_package")
        try:
            raw = base64.b64decode(value, validate=True)
            package = load_character_package(raw)
        except (ValueError, RecursionError):
            raise APIError(422, "invalid_package") from None
        if len(raw) > _MAX_PACKAGE or any(package.documents["identity.json"].get(k) != v
                                          for k, v in self._identity(g).items()):
            raise APIError(403, "package_scope_mismatch")
        return raw, package

    @staticmethod
    def _instance(cur, ids, *, lock=False):
        cur.execute(f"SELECT revision,initialized,package FROM ce1_instance WHERE {_SCOPE}"
                    + (" FOR UPDATE" if lock else ""), ids)
        row = cur.fetchone()
        if row is None:
            raise APIError(404, "not_found")
        return row

    def _details(self, g, row):
        return {"id": g.instance_id, **self._identity(g), "revision": row[0],
                "initialized": row[1], "has_package": row[2] is not None}

    def _session(self, cur, ids, cid):
        cur.execute(f"SELECT channel_context FROM ce1_conversation WHERE {_SCOPE} AND conversation_id=%s::uuid",
                    (*ids, cid))
        row = cur.fetchone()
        if row is None:
            raise APIError(404, "not_found")
        return row[0]

    def _ledger(self, g, cls, **kw):
        return cls(self.connect, brand_id=g.brand_id, character_id=g.character_id,
                   scope=Scope(g.instance_id, g.timeline_id, g.actor_id, g.actor_id), **kw)

    @staticmethod
    def _page(query):
        if set(query) - {"limit", "cursor", "query"}:
            raise APIError(400, "invalid_query")
        cap = query.get("limit", "20")
        if not re.fullmatch(r"[1-9][0-9]?", cap) or int(cap) > _PAGE:
            raise APIError(400, "invalid_limit")
        cursor = query.get("cursor")
        if cursor is None:
            return 0, int(cap)
        try:
            raw = base64.b64decode(cursor, altchars=b"-_", validate=True)
            if re.fullmatch(rb"[0-9]{1,6}", raw) is None:
                raise ValueError()
            return int(raw), int(cap)
        except ValueError:
            raise APIError(400, "invalid_cursor") from None

    @staticmethod
    def _paged(rows, start, limit, *, next_at=None):
        rows = list(rows)
        if next_at is None and len(rows) > start + limit:
            next_at = start + limit
        return {"items": rows[start:start + limit],
                "next_cursor": base64.urlsafe_b64encode(str(next_at).encode()).decode()
                               if next_at is not None else None}

    def execute(self, grant, request):
        try:
            return self._execute(grant, request)
        except NotFound:
            raise APIError(404, "not_found") from None
        except SimulationScopeNotFound:
            raise APIError(409, "simulation_not_initialized") from None
        except (SimulationConflict, Conflict):
            raise APIError(409, "state_conflict") from None

    def _execute(self, g, request):
        action, data = request.action, request.payload
        ids = self._scope(g)
        if request.query and action not in {"list_messages", "list_memories", "list_relationships", "list_goals", "list_journal"}:
            raise APIError(400, "invalid_query")
        if action == "read_operation":
            self._only(data)
            with self._tx() as cur:
                return 200, self._operation_projection(cur, ids, request.args["id"])
        if action in _OPERATIONS:
            if self.operation is None:
                raise APIError(503, "operation_adapter_unavailable")
            # Open no new CORE/Characters authorization path here. The runtime
            # adapter must use the live grant and the existing per-operation ledger.
            return self.operation(g, request)
        if action == "create_instance":
            self._only(data, ("package", "dry_run"), required=("character_id", "timeline_id"))
            if any(data[k] != getattr(g, k) for k in ("character_id", "timeline_id")):
                raise APIError(403, "forbidden")
            if "dry_run" in data and type(data["dry_run"]) is not bool:
                raise APIError(422, "invalid_schema")
            raw = self._check_zip(g, data["package"])[0] if "package" in data else None
            if data.get("dry_run"):
                with self._tx() as cur:
                    cur.execute(f"SELECT EXISTS (SELECT 1 FROM ce1_instance WHERE {_SCOPE})", ids)
                    return 200, {"valid": True, "conflict": cur.fetchone()[0], "applied": False}
            return self._mutation(g, request, raw=raw)
        if action in _LOCAL_MUTATIONS:
            return self._mutation(g, request)
        if action == "export_instance":
            self._only(data, ("include_private",))
            private = data.get("include_private", False)
            if type(private) is not bool:
                raise APIError(422, "invalid_schema")
            if private and (not g.private_export or g.export_owner is not None):
                raise APIError(403, "private_export_forbidden")
            export_ids = (*ids[:-1], g.export_owner) if g.export_owner is not None else ids
            with self._tx() as cur:
                row = self._instance(cur, export_ids)
            if row[2] is None:
                raise APIError(409, "no_package_available")
            package = load_character_package(bytes(row[2]))
            return 200, export_character_package(package, include_private=private)
        self._only(data)
        with self._tx() as cur:
            if action == "list_instances":
                cur.execute(f"SELECT revision,initialized,package IS NOT NULL FROM ce1_instance WHERE {_SCOPE}", ids)
                row = cur.fetchone()
                return 200, {"items": [] if row is None else [self._details(g, (row[0], row[1], True if row[2] else None))]}
            row = self._instance(cur, ids)
            context = self._session(cur, ids, request.args["cid"]) if action == "list_messages" else None
            if action == "list_journal":
                start, limit = self._page(request.query)
                scope = Scope(g.instance_id, g.timeline_id, g.actor_id, g.actor_id)
                cur.execute("""SELECT kind,period_key,draft_id,receipt::text FROM ce5_cycle_journal
                    WHERE brand_id=%s AND character_id=%s AND scope_digest=%s
                    ORDER BY period_key,kind,draft_id LIMIT %s OFFSET %s""",
                            (g.brand_id, g.character_id, _scope_key(scope), limit + 1, start))
                items = [{"kind": item[0], "period": item[1], "id": item[2], "record": json.loads(item[3])}
                         for item in cur.fetchall()]
                return 200, self._paged(items[:limit], 0, limit, next_at=start + limit if len(items) > limit else None)
        if action == "read_instance":
            return 200, self._details(g, row)
        if action == "read_profile":
            docs = load_character_package(bytes(row[2])).documents if row[2] else {}
            return 200, {"revision": row[0], "personality": docs.get("personality.json"),
                         "appearance": docs.get("appearance.json")}
        if action == "read_state":
            snap = self._ledger(g, TurnLedger).snapshot()
            return 200, {"revision": snap.revision, "state": snap.state}
        start, limit = self._page(request.query)
        if action == "list_messages":
            principal = VerifiedInterlocutor(g.brand_id, g.actor_id, frozenset({(g.character_id, context)}))
            page = PostgresSessionHistory(self.connect).history(principal, g.character_id, context, after=start, limit=limit)
            return 200, self._paged(page.entries, 0, limit, next_at=page.next_after)
        if action == "list_goals":
            return 200, self._paged(self._ledger(g, GoalLedger).list_goals(), start, limit)
        if action == "list_relationships":
            snap = self._ledger(g, TurnLedger).snapshot()
            return 200, self._paged([{"id": k, "record": v} for k, v in
                                      sorted(snap.state["relationships"].items())], start, limit)
        raise APIError(404, "not_found")

    @staticmethod
    def _operation_projection(cur, ids, op_id, *, lock=False):
        if not re.fullmatch(r"[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}", op_id):
            raise APIError(404, "not_found")
        cur.execute(f"""SELECT action,status,result::text FROM ce1_simulator_operation
            WHERE {_SCOPE} AND operation_id=%s::uuid""" + (" FOR UPDATE" if lock else ""),
                    (*ids, op_id))
        row = cur.fetchone()
        if row is None:
            raise APIError(404, "not_found")
        return {"operation_id": op_id, "action": row[0], "status": row[1],
                "result": json.loads(row[2]) if row[2] else None}

    def run_simulation(self, grant, op_id):
        """Trusted executor entry point. Caller must re-resolve the live grant.

        A database row is the claim. Calculation and receipt commit in a single
        transaction; another worker or cancellation never re-applies an event.
        """
        from .api_v1 import Grant
        if type(grant) is not Grant or "run_simulation" not in grant.operations:
            raise APIError(403, "forbidden")
        ids = self._scope(grant)
        with self._tx() as cur:
            self._instance(cur, ids, lock=True)
            operation = self._operation_projection(cur, ids, op_id, lock=True)
            if operation["action"] not in grant.operations:
                raise APIError(403, "forbidden")
            if operation["status"] != "pending":
                return operation
            cur.execute(f"SELECT command::text FROM ce1_simulator_operation WHERE {_SCOPE} AND operation_id=%s::uuid",
                        (*ids, op_id))
            command = _command(json.loads(cur.fetchone()[0]))
            ledger = self._ledger(grant, SupportLedger, mode_aware=True)
            cur.execute("SAVEPOINT ce1_simulation_work")
            try:
                receipt = ledger._commit_simulation(cur, command)
            except (SimulationConflict, SimulationScopeNotFound, NotFound):
                cur.execute("ROLLBACK TO SAVEPOINT ce1_simulation_work")
                status, result = "failed", {"code": "simulation_conflict"}
            else:
                status, result = "completed", {"revision": receipt.revision, "has_more": receipt.has_more}
            cur.execute("RELEASE SAVEPOINT ce1_simulation_work")
            cur.execute(f"""UPDATE ce1_simulator_operation SET status=%s,result=%s::jsonb
                            WHERE {_SCOPE} AND operation_id=%s::uuid""",
                        (status, encode(result).decode(), *ids, op_id))
            return {**operation, "status": status, "result": result}

    def _schedule_simulation(self, cursor, grant, action, data):
        if action == "advance":
            self._only(data, required=("revision",))
        else:
            self._only(data, ("rate",), required=("enabled", "revision"))
            if type(data["enabled"]) is not bool:
                raise APIError(422, "invalid_aging")
        rate = data.get("rate")
        if rate is not None:
            if type(rate) not in (str, int) or re.fullmatch(r"[0-9]{1,3}(?:\.[0-9]{1,4})?", str(rate)) is None:
                raise APIError(422, "invalid_aging")
            rate = Decimal(rate)
        op_id = str(uuid4())
        command = SimulationCommand(op_id, data["revision"], self.now(), SimulationPolicy("ce5-v1"),
                                    data.get("enabled"), rate)
        cursor.execute(f"""INSERT INTO ce1_simulator_operation ({_COLS},operation_id,action,command)
                           VALUES ({_KEYS},%s::uuid,%s,%s::jsonb)""",
                       (*self._scope(grant), op_id, action, encode(command).decode()))
        return 202, {"operation_id": op_id, "action": action, "status": "pending", "result": None}

    @staticmethod
    def _initial_state(raw):
        result = {k: {} for k in ("traits", "values", "preferences", "relationships")}
        result["applied_events"] = []
        if raw is None:
            return result
        documents = load_character_package(bytes(raw)).documents
        for collection, name in (("traits", "personality"), ("values", "values"),
                                 ("preferences", "preferences"), ("relationships", "relationships")):
            records = documents[f"{name}.json"].get(collection)
            if records is None:
                continue
            if type(records) is not dict:
                raise APIError(422, "invalid_initial_character_state")
            fields = BASE_RECORD | ({"tier"} if collection == "values" else set())
            for key, record in records.items():
                # Keep incomplete facts as unknown in the package; do not make
                # them mutable with invented defaults for bounds or stability.
                if (type(record) is dict and fields <= record.keys() and
                        all(record[f] is not None for f in fields - {"value"})):
                    initial = {f: record[f] for f in fields}
                    preference = {"frequency", "formedness", "significance"}
                    if collection == "preferences" and preference <= record.keys():
                        initial.update({f: record[f] for f in preference})
                    result[collection][key] = initial
        reduce_proposals(result, (), spent={}, evidence_ids=frozenset())
        return result

    def _mutation(self, g, request, *, raw=None):
        action, data, ids = request.action, request.payload, self._scope(g)
        wire = json.dumps([request.args, data, request.if_match], ensure_ascii=True,
                          sort_keys=True, separators=(",", ":"), allow_nan=False).encode()
        # Include content in the digest but never copy it to audit receipts.
        digest = hashlib.sha256(wire).hexdigest()
        with self._tx() as cur:
            # Even creation before a row exists is serialized across workers,
            # without a lock spanning an inference or external request.
            cur.execute("SELECT pg_advisory_xact_lock(hashtext(%s)::bigint)",
                        (json.dumps(ids, separators=(",", ":")),))
            cur.execute(f"SELECT request_digest,response::text FROM ce1_receipt WHERE {_SCOPE} "
                        "AND action=%s AND request_key=%s", (*ids, action, request.key))
            previous = cur.fetchone()
            if previous is not None:
                if previous[0] != digest:
                    raise APIError(409, "idempotency_conflict")
                status, result = json.loads(previous[1])
                return status, result
            if action == "create_instance":
                cur.execute(f"""INSERT INTO ce1_instance ({_COLS},package)
                                VALUES ({_KEYS},%s) ON CONFLICT DO NOTHING""", (*ids, raw))
                if cur.rowcount != 1:
                    raise APIError(409, "instance_exists")
                code, result = 201, self._details(g, (0, False, raw))
            else:
                revision, initialized, raw = self._instance(cur, ids, lock=True)
                if action in _SIMULATOR:
                    if not initialized:
                        raise APIError(409, "simulation_not_initialized")
                    code, result = self._schedule_simulation(cur, g, action, data)
                elif action == "cancel_operation":
                    self._only(data)
                    op_id = request.args["id"]
                    result = self._operation_projection(cur, ids, op_id, lock=True)
                    if result["status"] == "pending":
                        cur.execute(f"""UPDATE ce1_simulator_operation SET status='cancelled'
                            WHERE {_SCOPE} AND operation_id=%s::uuid""", (*ids, op_id))
                        result["status"] = "cancelled"
                    code = 200
                elif action == "initialize":
                    self._only(data)
                    if not initialized:
                        state = self._initial_state(raw)
                        scope = Scope(g.instance_id, g.timeline_id, g.actor_id, g.actor_id)
                        cur.execute("""INSERT INTO ce5_snapshot
                            (brand_id,character_id,scope_digest,instance_id,timeline_id,principal_id,
                             actor_id,policy_revision,state,budget_day_utc)
                            VALUES (%s,%s,%s,%s,%s,%s,%s,0,%s::jsonb,%s)
                            ON CONFLICT (brand_id,character_id,scope_digest) DO NOTHING""",
                                    (g.brand_id, g.character_id, _scope_key(scope), g.instance_id,
                                     g.timeline_id, g.actor_id, g.actor_id, encode(state).decode(), self.now().date()))
                        from .ce5_support_postgres import _serialize, _wire
                        from dataclasses import asdict
                        checkpoint = _serialize(_wire(asdict(SimulationCheckpoint(self.now()))))
                        cur.execute("""INSERT INTO ce5_simulation
                            (brand_id,character_id,scope_digest,initial_checkpoint,checkpoint)
                            VALUES (%s,%s,%s,%s::jsonb,%s::jsonb)
                            ON CONFLICT (brand_id,character_id,scope_digest) DO NOTHING""",
                                    (g.brand_id, g.character_id, _scope_key(scope), checkpoint, checkpoint))
                        cur.execute(f"""UPDATE ce1_instance SET initialized=TRUE, revision=revision+1
                                        WHERE {_SCOPE}""", ids)
                    code, result = 202, self._details(g, (revision + (not initialized), True, raw))
                elif action == "create_conversation":
                    self._only(data, required=("channel_context",))
                    context = data["channel_context"]
                    if type(context) is not str or re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._:@-]{0,127}", context) is None:
                        raise APIError(422, "invalid_context")
                    cur.execute(f"SELECT conversation_id::text FROM ce1_conversation WHERE {_SCOPE} AND channel_context=%s",
                                (*ids, context))
                    row = cur.fetchone()
                    cid = row[0] if row is not None else str(uuid4())
                    if row is None:
                        cur.execute(f"""INSERT INTO ce1_conversation ({_COLS},channel_context,conversation_id)
                                        VALUES ({_KEYS},%s,%s::uuid)""", (*ids, context, cid))
                    code, result = (200 if row is not None else 201), {"id": cid}
                else:
                    self._only(data, required=("appearance",))
                    if request.if_match is None or request.if_match != revision:
                        raise APIError(412, "revision_mismatch")
                    if raw is None:
                        raise APIError(409, "no_package_available")
                    package = load_character_package(bytes(raw))
                    # Personality/protected definitions are intentionally not
                    # editable here, even with profile-write.
                    docs = {**package.documents, "appearance.json": data["appearance"]}
                    raw = export_character_package(CharacterPackage(package.manifest, docs, package.memory),
                                                   include_private=True)
                    cur.execute(f"UPDATE ce1_instance SET package=%s,revision=revision+1 WHERE {_SCOPE}", (raw, *ids))
                    code, result = 200, self._details(g, (revision + 1, initialized, raw))
            cur.execute(f"""INSERT INTO ce1_receipt ({_COLS},action,request_key,request_digest,response)
                            VALUES ({_KEYS},%s,%s,%s,%s::jsonb)""",
                        (*ids, action, request.key, digest, encode([code, result]).decode()))
            return code, result
