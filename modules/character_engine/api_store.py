"""Transactional CE1 instance/package operations; called only after verified grants."""

from __future__ import annotations

import base64
import hashlib
import json
import re
from contextlib import contextmanager
from dataclasses import asdict, replace
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from uuid import uuid4

from .api_v1 import APIError, Grant, Request, encode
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
                    "cancel_operation", "delete_instance", "approve_profile", "propose_profile"} | _SIMULATOR
_OPERATIONS = {"create_turn", "reflect", "list_memories"}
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
        return g.brand_id, g.character_id, g.timeline_id, g.instance_id, g.management_owner or g.actor_id

    @staticmethod
    def _management_key(actor, key):
        return hashlib.sha256(encode(["ce1-management", actor, key])).hexdigest()

    def resolve_management_instance(self, instance, brands, *, delete_key=None):
        if not brands:
            raise APIError(403, "forbidden")
        with self._tx() as cur:
            if delete_key is not None and brands == "*":
                cur.execute("""SELECT brand_id,character_id,timeline_id,owner_id FROM ce1_receipt
                    WHERE instance_id=%s AND action='delete_instance' AND request_key=%s""",
                            (instance, self._management_key(*delete_key)))
                if (prior := cur.fetchone()) is not None:
                    return prior
            sql = "SELECT brand_id,character_id,timeline_id,owner_id FROM ce1_instance WHERE instance_id=%s"
            cur.execute(sql if brands == "*" else sql + " AND brand_id=ANY(%s::text[])",
                        (instance,) if brands == "*" else (instance, brands.split(",")))
            row = cur.fetchone()
        if row is None:
            raise APIError(404, "not_found")
        return row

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
        owner = g.management_owner or g.actor_id
        return cls(self.connect, brand_id=g.brand_id, character_id=g.character_id,
                   scope=Scope(g.instance_id, g.timeline_id, owner, owner), **kw)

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
        if action == "list_approvals":
            if g.management_owner is None:
                raise APIError(403, "forbidden")
            self._only(data)
            with self._tx() as cur:
                revision, _, _ = self._instance(cur, ids)
                cur.execute(f"""SELECT approval_id::text,proposed_delta::text,expires_at
                    FROM ce1_protected_approval WHERE {_SCOPE} AND approved_at IS NULL
                    AND base_revision=%s AND expires_at>%s ORDER BY expires_at,approval_id LIMIT %s""",
                            (*ids, revision, self.now(), _PAGE))
                return 200, {"items": [{"approval_id": ident, **json.loads(proposal), "revision": revision,
                                         "expires_at": expires.astimezone(timezone.utc).isoformat()}
                                        for ident, proposal, expires in cur.fetchall()]}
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

    def _schedule_simulation(self, cursor, grant, action, data, *, now=None):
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
        command = SimulationCommand(op_id, data["revision"], now or self.now(), SimulationPolicy("ce5-v1"),
                                    data.get("enabled"), rate)
        cursor.execute(f"""INSERT INTO ce1_simulator_operation ({_COLS},operation_id,action,command)
                           VALUES ({_KEYS},%s::uuid,%s,%s::jsonb)""",
                       (*self._scope(grant), op_id, action, encode(command).decode()))
        if action == "configure_aging" and grant.management_owner is not None:
            # Management is bounded and local: execute while the live HTTP grant
            # is valid, in the same transaction as the idempotency receipt.
            ledger = self._ledger(grant, SupportLedger, mode_aware=True)
            receipt = ledger._commit_simulation(cursor, command)
            # CE5's maximum detailed/coarse window can spill over 220 segments
            # once. Continue with the same effective time and current revision.
            if receipt.has_more:
                receipt = ledger._commit_simulation(cursor, replace(
                    command, request_id=str(uuid4()), expected_revision=receipt.revision))
            if receipt.has_more or receipt.clock_rollback:
                raise SimulationConflict("aging change could not be applied")
            result = {"revision": receipt.revision, "has_more": False}
            cursor.execute(f"""UPDATE ce1_simulator_operation SET status='completed',result=%s::jsonb
                WHERE {_SCOPE} AND operation_id=%s::uuid""", (encode(result).decode(), *self._scope(grant), op_id))
            return 200, {"operation_id": op_id, "action": action, "status": "completed", "result": result}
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

    def _initialize(self, cur, g, raw, now):
        ids = self._scope(g)
        state = self._initial_state(raw)
        scope = Scope(g.instance_id, g.timeline_id, ids[-1], ids[-1])
        cur.execute("""INSERT INTO ce5_snapshot
            (brand_id,character_id,scope_digest,instance_id,timeline_id,principal_id,
             actor_id,policy_revision,state,budget_day_utc)
            VALUES (%s,%s,%s,%s,%s,%s,%s,0,%s::jsonb,%s)
            ON CONFLICT (brand_id,character_id,scope_digest) DO NOTHING""",
                    (g.brand_id, g.character_id, _scope_key(scope), g.instance_id,
                     g.timeline_id, ids[-1], ids[-1], encode(state).decode(), now.date()))
        from .ce5_support_postgres import _serialize, _wire
        checkpoint = _serialize(_wire(asdict(SimulationCheckpoint(now))))
        cur.execute("""INSERT INTO ce5_simulation
            (brand_id,character_id,scope_digest,initial_checkpoint,checkpoint)
            VALUES (%s,%s,%s,%s::jsonb,%s::jsonb)
            ON CONFLICT (brand_id,character_id,scope_digest) DO NOTHING""",
                    (g.brand_id, g.character_id, _scope_key(scope), checkpoint, checkpoint))
        cur.execute(f"""UPDATE ce1_instance SET initialized=TRUE, revision=revision+1
                        WHERE {_SCOPE}""", ids)

    @staticmethod
    def _protected_change(package, proposal):
        Store._only(proposal, required=("trait", "changes"))
        trait, changes = proposal["trait"], proposal["changes"]
        if (type(trait) is not str or re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,127}", trait) is None
                or type(changes) is not dict or not changes
                or set(changes) - {"min", "max", "protected"}):
            raise APIError(422, "invalid_protected_change")
        if "protected" in changes and type(changes["protected"]) is not bool:
            raise APIError(422, "invalid_protected_change")
        if any(type(changes[k]) is not str or re.fullmatch(r"[0-9]{1,3}\.[0-9]{4}", changes[k]) is None
               for k in ("min", "max") if k in changes):
            raise APIError(422, "invalid_protected_change")
        personality = package.documents["personality.json"]
        traits = personality.get("traits") or {}
        current = traits.get(trait)
        if type(current) is not dict or not (current.get("protected") is True or changes.get("protected") is True):
            raise APIError(422, "invalid_protected_change")
        if all(current.get(k) == v for k, v in changes.items()):
            raise APIError(422, "empty_protected_change")
        documents = {**package.documents,
                     "personality.json": {**personality, "traits": {**traits, trait: {**current, **changes}}}}
        updated = export_character_package(CharacterPackage(package.manifest, documents, package.memory),
                                           include_private=True)
        return trait, changes, updated

    def _stage_protected(self, cur, g, proposal, *, revision, raw):
        if raw is None:
            raise APIError(409, "no_package_available")
        self._protected_change(load_character_package(bytes(raw)), proposal)
        approval_id = str(uuid4())
        expires = self.now() + timedelta(days=1)
        cur.execute(f"""INSERT INTO ce1_protected_approval ({_COLS},approval_id,base_revision,
            proposed_delta,proposed_by,expires_at) VALUES ({_KEYS},%s::uuid,%s,%s::jsonb,%s,%s)""",
                    (*self._scope(g), approval_id, revision, encode(proposal).decode(), g.actor_id, expires))
        return 201, {"approval_id": approval_id, "status": "pending", "revision": revision, "expires_at": expires.astimezone(timezone.utc).isoformat()}

    def stage_engine_profile_change(self, grant, proposal, *, base_revision, source_id):
        """Internal producer only; never infer or persist a proposal from untrusted chat.

        The engine caller must own the verified CE1 scope and supply one
        validated proposal tied to its source operation and reviewed revision.
        This port only stages; approving still requires a real administrator.
        """
        if (type(grant) is not Grant or grant.management_owner is not None
                or "propose_protected_from_engine" not in grant.operations):
            raise APIError(403, "forbidden")
        if (type(source_id) is not str or re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._:-]{0,127}", source_id) is None
                or type(base_revision) is not int or base_revision < 0 or type(proposal) is not dict):
            raise APIError(422, "invalid_protected_change")
        internal = replace(grant, actor_id="@character-engine", management_owner=grant.actor_id)
        return self._mutation(internal, Request("propose_profile", {"id": grant.instance_id},
                                                {}, proposal, source_id, base_revision))

    def _approve_protected(self, cur, g, request, *, revision, raw):
        self._only(request.payload)
        approval_id = request.args["approval_id"]
        if re.fullmatch(r"[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}", approval_id) is None:
            raise APIError(404, "not_found")
        ids = self._scope(g)
        cur.execute(f"""SELECT base_revision,proposed_delta::text,approved_at IS NOT NULL,
            expires_at<=%s FROM ce1_protected_approval WHERE {_SCOPE} AND approval_id=%s::uuid FOR UPDATE""",
                    (self.now(), *ids, approval_id))
        row = cur.fetchone()
        if row is None:
            raise APIError(404, "not_found")
        base_revision, proposal, approved, expired = row
        if approved or expired or base_revision != revision:
            raise APIError(409, "approval_not_pending")
        if raw is None:
            raise APIError(409, "no_package_available")
        trait, changes, updated = self._protected_change(load_character_package(bytes(raw)), json.loads(proposal))

        # Apply the approved definition to the package and existing live
        # snapshots of this instance atomically. Never clamp existing values
        # silently or mutate another timeline / character.
        cur.execute("""SELECT scope_digest,state::text FROM ce5_snapshot
            WHERE (brand_id,character_id,timeline_id,instance_id)=(%s,%s,%s,%s)
            ORDER BY scope_digest FOR UPDATE""", ids[:-1])
        for digest, state_json in cur.fetchall():
            state = json.loads(state_json)
            if trait not in state["traits"]:
                continue
            state["traits"][trait].update(changes)
            try:
                reduce_proposals(state, (), spent={}, evidence_ids=frozenset())
            except ValueError:
                raise APIError(409, "protected_change_conflicts_with_runtime") from None
            cur.execute("""UPDATE ce5_snapshot SET state=%s::jsonb,revision=revision+1
                WHERE brand_id=%s AND character_id=%s AND scope_digest=%s""",
                        (encode(state).decode(), g.brand_id, g.character_id, digest))
        cur.execute(f"UPDATE ce1_instance SET package=%s,revision=revision+1 WHERE {_SCOPE}", (updated, *ids))
        cur.execute(f"""UPDATE ce1_protected_approval SET approved_by=%s,approved_at=%s
            WHERE {_SCOPE} AND approval_id=%s::uuid""", (g.actor_id, self.now(), *ids, approval_id))
        return 200, {"approval_id": approval_id, "status": "approved", "revision": revision + 1}

    def _delete_instance(self, cur, g, data):
        self._only(data, required=("confirm_instance_id",))
        if data["confirm_instance_id"] != g.instance_id:
            raise APIError(422, "delete_confirmation_required")
        ids = self._scope(g)
        # Telegram bindings and histories are not owned by a CE1 package.
        # Fail closed if removing this instance would break a live binding.
        cur.execute("""SELECT 1 FROM ce6_telegram_grant
            WHERE (brand_id,character_id,instance_id,context_id)=(%s,%s,%s,%s)
            LIMIT 1 FOR UPDATE""", (g.brand_id, g.character_id, g.instance_id, g.timeline_id))
        if cur.fetchone() is not None:
            raise APIError(409, "instance_has_telegram_binding")

        # Legacy history digests have no instance/timeline provenance.
        # Do not destroy data that could belong to another conversation consumer.
        cur.execute(f"SELECT channel_context FROM ce1_conversation WHERE {_SCOPE}", ids)
        for (context,) in cur.fetchall():
            principal = VerifiedInterlocutor(g.brand_id, ids[-1], frozenset({(g.character_id, context)}))
            digest = principal.session_id(g.character_id, context)
            cur.execute("SELECT 1 FROM ce6_conversation_scope WHERE scope_digest=%s FOR UPDATE", (digest,))
            if cur.fetchone() is not None:
                raise APIError(409, "instance_has_unattributed_history")

        cur.execute("""DELETE FROM ce5_snapshot
            WHERE (brand_id,character_id,timeline_id,instance_id)=(%s,%s,%s,%s)""", ids[:-1])
        cur.execute(f"DELETE FROM ce1_receipt WHERE {_SCOPE} AND action<>'delete_instance'", ids)
        cur.execute(f"DELETE FROM ce1_instance WHERE {_SCOPE}", ids)
        return 200, {"id": g.instance_id, "deleted": True}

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
            # Same instance can be managed by more than one verified actor.
            request_key = (self._management_key(g.actor_id, request.key)
                           if g.management_owner is not None else request.key)
            cur.execute(f"SELECT request_digest,response::text FROM ce1_receipt WHERE {_SCOPE} "
                        "AND action=%s AND request_key=%s", (*ids, action, request_key))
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
                if action == "propose_profile":
                    if g.management_owner is None:
                        raise APIError(403, "forbidden")
                    if request.if_match is not None and request.if_match != revision:
                        raise APIError(412, "revision_mismatch")
                    code, result = self._stage_protected(cur, g, data, revision=revision, raw=raw)
                elif action == "approve_profile":
                    if g.management_owner is None:
                        raise APIError(403, "forbidden")
                    code, result = self._approve_protected(cur, g, request, revision=revision, raw=raw)
                elif action == "delete_instance":
                    # There is no generic trusted-resolver deletion capability.
                    if g.management_owner is None:
                        raise APIError(403, "forbidden")
                    code, result = self._delete_instance(cur, g, data)
                elif action in _SIMULATOR:
                    now = self.now()
                    if not initialized:
                        if action != "configure_aging" or g.management_owner is None:
                            raise APIError(409, "simulation_not_initialized")
                        self._initialize(cur, g, raw, now)
                    code, result = self._schedule_simulation(cur, g, action, data, now=now)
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
                        self._initialize(cur, g, raw, self.now())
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
                        (*ids, action, request_key, digest, encode([code, result]).decode()))
            return code, result
