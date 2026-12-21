"""Local opt-in event tape. One instrument, immutable configuration and bounded segment per SQLite file."""
from __future__ import annotations

from dataclasses import dataclass, replace
import json
import sqlite3

from quantinsight.trade_flow import CausalHistoryUnavailable, bybit_linear_listing
from .common import Candle, DetectorFrame, SCHEMA_VERSION, canonical_hash, clock, require_book, wire
from .mss import MSSConfig, MSSDetector
from .sweep import COVERAGE_VERSION, SweepConfig, SweepDetector, _bar_coverage
from .zones import ZoneFrame


def _pack(value):
    return json.dumps(wire(value), ensure_ascii=False, sort_keys=True, allow_nan=False, separators=(",", ":"))


@dataclass(frozen=True, slots=True)
class TapeReceipt:
    segment: str
    sequence: int
    digest: str

    def __post_init__(self):
        if (type(self.sequence) is not int or self.sequence < 0 or
                any(not isinstance(x,str) or len(x) != 64 or any(c not in "0123456789abcdef" for c in x)
                    for x in (self.segment,self.digest))):
            raise ValueError("invalid tape receipt")

    def to_dict(self):
        return wire(self)

    @classmethod
    def from_dict(cls, row):
        return cls(**row)


class StructureJournal:
    """Append closed candles and zone publications in receipt order. Reconstruction uses the same .push().

    Non-monotone economic times are allowed. The caller supplies the actual processing/publication clock.
    The stored receipt is a checkpoint for decisions at tied millisecond timestamps.
    """
    def __init__(self, path, book, *, sweep_config: SweepConfig, mss_config: MSSConfig,
                 sweep_minutes=15, sweep_basis="LAST", mss_basis="LAST", known_at_ms: int,
                 history_kind="observed", max_inputs=32_768, max_output_versions=131_072,
                 segment="default", allow_model_changes=False, continuous_zone_coverage=False):
        self.book = require_book(book)
        if type(allow_model_changes) is not bool:
            raise ValueError("allow_model_changes must be boolean")
        self.allow_model_changes = allow_model_changes
        if type(continuous_zone_coverage) is not bool:
            raise ValueError("continuous_zone_coverage must be boolean")
        self.continuous_zone_coverage = continuous_zone_coverage
        self.sweep_config = replace(sweep_config, known_at_ms=max(clock(known_at_ms), sweep_config.known_at_ms))
        self.mss_config = replace(mss_config, known_at_ms=max(known_at_ms, mss_config.known_at_ms))
        self.sweep_minutes, self.sweep_basis, self.mss_basis = sweep_minutes, sweep_basis, mss_basis
        self.known_at_ms = clock(known_at_ms)
        if (history_kind not in ("observed","reconciled","simulated") or not segment or
                any(type(n) is not int or n < 1 for n in (max_inputs,max_output_versions))):
            raise ValueError("invalid capture profile or retention")
        self.history_kind, self.max_inputs, self.max_outputs = history_kind, max_inputs, max_output_versions
        self.segment = canonical_hash((SCHEMA_VERSION, book, sweep_config, mss_config, sweep_minutes,
                                       sweep_basis, mss_basis, known_at_ms, history_kind, segment, max_inputs,max_output_versions))
        listing = bybit_linear_listing(book.symbol) if book.venue == "bybit" else None
        self.bybit_listing_identity = (listing.launch_time_ms, listing.symbol_id) if listing else None
        if self.bybit_listing_identity is not None:
            self.segment = canonical_hash((self.segment, "bybit_listing.v1", self.bybit_listing_identity))
        if allow_model_changes:
            self.segment = canonical_hash((self.segment,"explicit_model_vintages.v1"))
        if continuous_zone_coverage:
            self.segment = canonical_hash((self.segment,COVERAGE_VERSION))
        self._reset()
        self._db = sqlite3.connect(path)
        self._seq = -1
        try:
            with self._db:
                self._db.execute("BEGIN IMMEDIATE")
                if not self._db.execute("SELECT 1 FROM sqlite_master LIMIT 1").fetchone():
                    ddl = """
                        CREATE TABLE segment(identity TEXT NOT NULL);
                        CREATE TABLE inputs(seq INTEGER PRIMARY KEY, lane TEXT, stamp INTEGER, rev INTEGER,
                            pub INTEGER, payload TEXT, digest TEXT, UNIQUE(lane,stamp,rev));
                        CREATE INDEX inputs_pub ON inputs(pub,seq);
                        CREATE INDEX inputs_lane_pub ON inputs(lane,pub,seq);
                        CREATE TABLE frames(lane TEXT, stamp INTEGER, seq INTEGER, pub INTEGER, payload TEXT,
                            PRIMARY KEY(lane,stamp,seq));
                        CREATE INDEX frames_receipt ON frames(seq);
                        CREATE TABLE changes(seq INTEGER, lane TEXT, event_id TEXT, action TEXT, payload TEXT);
                        CREATE INDEX changes_seq ON changes(seq);
                    """
                    for statement in ddl.split(";"):
                        if statement.strip():
                            self._db.execute(statement)
                    self._db.execute("INSERT INTO segment VALUES(?)",(self.segment,))
                if self._db.execute("SELECT identity FROM segment").fetchall() != [(self.segment,)]:
                    raise ValueError("capture configuration differs from stored segment")
        except Exception:
            self._db.close()
            raise

    def _reset(self):
        self._models = {"sweep": SweepDetector(self.book,self.sweep_minutes,self.sweep_config,price_basis=self.sweep_basis,
                                                continuous_zone_coverage=self.continuous_zone_coverage),
                        **{f"mss_{tf}": MSSDetector(self.book,tf,self.mss_config,price_basis=self.mss_basis)
                           for tf in (120,240)}}
        self._last = {}
        self._clocks = {}

    def close(self):
        self._db.close()

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()

    def _head(self):
        return self._db.execute("SELECT seq,pub,digest FROM inputs ORDER BY seq DESC LIMIT 1").fetchone() or (0,0,self.segment)

    @property
    def receipt(self):
        seq,_,digest = self._head()
        return TapeReceipt(self.segment,seq,digest)

    def _targets(self, candle):
        targets = []
        if candle.timeframe_minutes == self.sweep_minutes and candle.price_basis == self.sweep_basis:
            targets.append("sweep")
        if candle.timeframe_minutes in (120,240) and candle.price_basis == self.mss_basis:
            targets.append(f"mss_{candle.timeframe_minutes}")
        return targets

    def _zone(self, candle, first_seq):
        # At the open use the newest economic zone snapshot originally delivered
        # by then. Re-read its current revision only to withdraw unsupported claims.
        sql = """SELECT payload FROM inputs WHERE lane='zone' AND stamp=(
            SELECT stamp FROM inputs WHERE lane='zone' AND stamp<=? AND seq<=? AND pub<=?
            ORDER BY stamp DESC LIMIT 1) ORDER BY rev DESC LIMIT 1"""
        raw = self._db.execute(sql,(candle.start_ms,first_seq,candle.start_ms)).fetchone()
        initial = ZoneFrame.from_dict(json.loads(raw[0])) if raw else None
        if initial is not None and initial.available_at_ms > candle.start_ms:
            return replace(initial,status="ambiguous",reasons=("zone_corrected_after_open",)), (), (), initial.available_at_ms
        # One range scan per candle, irrespective of the number of episodes. All
        # intrabar vintages matter: a disappearance followed by reappearance is a gap.
        def footprint(frame):
            if frame is None or frame.status != "valid":
                return {}
            return {z.cluster_id:(z.source_side,z.lower,z.upper) for z in frame.clusters}

        opening = footprint(initial)
        stable = set(opening)
        ambiguous = set()
        witnesses = []
        changed = None
        witnessed_at = initial.available_at_ms if initial else 0
        newest = initial.effective_ms if initial else -1

        def observe(frame):
            nonlocal changed, witnessed_at
            witnesses.append(frame.evidence_id)
            witnessed_at = max(witnessed_at,frame.available_at_ms)
            levels = footprint(frame)
            differing = {key for key in opening.keys() | levels.keys() if opening.get(key) != levels.get(key)}
            if differing or initial is None or frame.status != initial.status:
                stable.difference_update(differing)
                ambiguous.update(differing)
                changed = frame

        rows = self._db.execute("""SELECT i.payload,i.stamp,
                    (SELECT j.payload FROM inputs j WHERE j.lane='zone' AND j.stamp=i.stamp
                     AND j.rev>i.rev AND j.seq>? ORDER BY j.rev DESC LIMIT 1)
                FROM inputs i WHERE i.lane='zone' AND i.pub>? AND i.pub<=? AND i.stamp<? AND i.seq<=?
                ORDER BY i.seq""",
                (first_seq,candle.start_ms,candle.end_ms,candle.end_ms,first_seq))
        for payload,stamp,correction in rows:
            if stamp < newest:
                continue
            newest = stamp
            seen = ZoneFrame.from_dict(json.loads(payload))
            observe(seen)
            if correction:
                observe(ZoneFrame.from_dict(json.loads(correction)))
        if changed and not stable:
            zone = replace(changed,status="ambiguous",reasons=("intrabar_zone_change",))
        elif changed:
            # This is a selection of the opening receipt. Do not assign a later
            # clock or geometry to the zones that survived every observed update.
            zone = replace(initial,clusters=tuple(z for z in initial.clusters if z.cluster_id in stable))
        else:
            zone = initial
        return zone, witnesses, tuple(sorted(ambiguous)), witnessed_at

    def _coverage(self, candle, first_seq):
        # The opening publication and in-bar renewals must have been available at the respective
        # physical times. Later revisions can only withdraw coverage of an already observed interval.
        opening = self._db.execute("""SELECT seq,stamp,payload FROM inputs WHERE lane='zone' AND
            stamp<=? AND pub<=? AND seq<=? ORDER BY stamp DESC,rev DESC LIMIT 1""",
            (candle.start_ms,candle.start_ms,first_seq)).fetchone()
        rows = self._db.execute("""SELECT seq,stamp,payload FROM inputs WHERE lane='zone' AND
            pub>? AND pub<? AND seq<=? ORDER BY seq LIMIT 257""",
            (candle.start_ms,candle.end_ms,first_seq)).fetchall()
        overflow = len(rows)>256
        rows = rows[:256]
        updates = [ZoneFrame.from_dict(json.loads(r[2])) for r in rows]
        first = ZoneFrame.from_dict(json.loads(opening[2])) if opening else None
        stamps = sorted({r[1] for r in ([opening] if opening else [])+rows})
        corrections = []
        if stamps:
            marks = ",".join("?" for _ in stamps)
            latest = self._db.execute(f"""SELECT i.payload FROM inputs i WHERE i.lane='zone' AND
                i.stamp IN ({marks}) AND (i.pub>=? OR i.seq>?) AND NOT EXISTS
                (SELECT 1 FROM inputs j WHERE j.lane='zone' AND j.stamp=i.stamp AND j.rev>i.rev)
                ORDER BY i.seq""",(*stamps,candle.end_ms,first_seq))
            corrections = [ZoneFrame.from_dict(json.loads(r[0])) for r in latest]
        return first, _bar_coverage(candle,first,updates,corrections,overflow=overflow)

    def _derive(self, candle, seq, pub):
        frames = []
        for lane in self._targets(candle):
            args = (candle,)
            lane_pub = pub
            witnesses = ()
            ambiguous = ()
            kwargs = {}
            coverage = None
            if lane == "sweep":
                if self.continuous_zone_coverage:
                    zone,coverage = self._coverage(candle,seq)
                    witnesses,ambiguous,witnessed_at = coverage.witnesses, sorted(coverage.changed_ids), coverage.receipt_ms
                    kwargs["_coverage"] = coverage
                else:
                    zone,witnesses,ambiguous,witnessed_at = self._zone(candle, seq)
                args += (zone,)
                lane_pub = max(pub,witnessed_at)
            effective = max(self._clocks.get(lane,0),lane_pub,self.known_at_ms)
            frame = self._models[lane].push(*args,published_at_ms=effective,**kwargs)
            if coverage:
                proof = {"mode":COVERAGE_VERSION,"proof_id":coverage.proof_id,
                         "covered_cluster_ids":sorted(coverage.covered_ids),"reasons":list(coverage.reasons),
                         "source_covered":coverage.source_covered,"witnesses":list(coverage.witnesses)}
                frame = replace(frame,features={**frame.features,"zone_coverage":proof})
            if ambiguous:
                features = {**frame.features,"ambiguous_cluster_ids":ambiguous,"search_status":"AMBIGUOUS"}
                status = frame.status
                if status == "VALID" and not any(ep["sweep_state"] == "SWEEP_CONFIRMED"
                                                 for ep in features.get("episodes",())):
                    status = "PARTIAL"
                frame = replace(frame,features=features,status=status,
                                reasons=tuple(dict.fromkeys((*frame.reasons,"intrabar_zone_change"))))
            if witnesses:
                frame = replace(frame,evidence_ids=tuple(dict.fromkeys((*frame.evidence_ids,*witnesses))))
            self._clocks[lane] = effective
            self._last[lane] = candle.start_ms
            frames.append((lane,frame))
        return frames

    def _rebuild(self):
        self._reset()
        # The latest input of each economic slot, streaming in chronological order.
        rows = self._db.execute("""SELECT i.payload,i.pub,
              (SELECT min(a.seq) FROM inputs a WHERE a.lane=i.lane AND a.stamp=i.stamp)
            FROM inputs i WHERE i.lane!='zone' AND NOT EXISTS
              (SELECT 1 FROM inputs j WHERE j.lane=i.lane AND j.stamp=i.stamp AND j.rev>i.rev)
            ORDER BY i.stamp,i.lane""")
        for raw,pub,seq in rows:
            yield from self._derive(Candle.from_dict(json.loads(raw)),seq,pub)

    def _write_frame(self,lane,frame,seq,pub):
        raw = _pack(frame)
        old = self._db.execute("SELECT payload FROM frames WHERE lane=? AND stamp=? ORDER BY seq DESC LIMIT 1",
                               (lane,frame.bar_end_ms)).fetchone()
        if old and old[0] == raw:
            return 0
        previous = {e["event_id"]:e for e in json.loads(old[0])["events"]} if old else {}
        current = {e.event_id:e.to_dict() for e in frame.events}
        changes = []
        for eid in previous.keys()-current.keys():
            changes.append((seq,lane,eid,"RETRACTED_DATA_CORRECTION",_pack(previous[eid])))
        for eid,value in current.items():
            if previous.get(eid) != value:
                changes.append((seq,lane,eid,"REVISED" if eid in previous else "PUBLISHED",_pack(value)))
        self._db.executemany("INSERT INTO changes VALUES(?,?,?,?,?)",sorted(changes,key=lambda c:c[2]))
        self._db.execute("INSERT INTO frames VALUES(?,?,?,?,?)",(lane,frame.bar_end_ms,seq,pub,raw))
        return 1

    def publish(self, value: Candle | ZoneFrame, *, published_at_ms: int) -> TapeReceipt:
        clock(published_at_ms)
        if value.book != self.book or value.clock_kind != self.history_kind or published_at_ms < max(
                self.known_at_ms,value.available_at_ms):
            raise ValueError("identity, capture perspective or publication clock mismatch")
        if isinstance(value,Candle):
            if not value.closed or not self._targets(value):
                raise ValueError("journal accepts only closed candles from declared lanes")
            lane, stamp = f"bar/{value.timeframe_minutes}/{value.price_basis}", value.start_ms
        elif isinstance(value,ZoneFrame):
            if value.available_at_ms != published_at_ms:
                raise ValueError("capture zone at its delivered available_at_ms")
            if value.source_type == "heatmap" and (value.bybit_listing_identity is not None or value.status == "valid"):
                if value.bybit_listing_identity != self.bybit_listing_identity:
                    raise ValueError("heatmap publication and journal Bybit listing identities differ")
            lane,stamp = "zone",value.effective_ms
        else:
            raise TypeError("expected a candle or zone publication")
        raw = _pack(value)
        with self._db:
            self._db.execute("BEGIN IMMEDIATE")
            last, watermark, digest = self._head()
            old = self._db.execute("SELECT rev,payload FROM inputs WHERE lane=? AND stamp=? ORDER BY rev DESC LIMIT 1",
                                   (lane,stamp)).fetchone()
            if old and value.revision <= old[0]:
                identical = self._db.execute("SELECT payload FROM inputs WHERE lane=? AND stamp=? AND rev=?",
                                             (lane,stamp,value.revision)).fetchone()
                if identical:
                    stored = json.loads(identical[0])
                    if identical[0] == raw:
                        return self.receipt
                    # Re-delivery preserves the first usable receipt. Conflicting
                    # source observations at the same revision are rejected.
                    if isinstance(value, Candle):
                        duplicate = value.to_dict()
                        for field in ("received_at_ms","available_at_ms"):
                            duplicate[field] = stored[field]
                        if duplicate == stored:
                            return self.receipt
                raise ValueError("conflicting or out-of-order input revision")
            if published_at_ms < watermark or last >= self.max_inputs:
                raise ValueError("out-of-order publication or segment capacity exhausted")
            try:
                if lane == "zone":
                    original = self._db.execute("SELECT payload FROM inputs WHERE lane='zone' ORDER BY seq LIMIT 1").fetchone()
                    if original:
                        definition = json.loads(original[0])
                        if any(definition[k] != getattr(value,k) for k in
                               ("source_type","price_basis","timeframe_minutes","config_hash","model_version")):
                            raise ValueError("zone source changed; start a separate configured segment")
                        # Source-outage records may lack the model configuration.
                        # A new known configuration needs a new reproducible segment.
                        if value.model_config_hash and not self.allow_model_changes:
                            row = self._db.execute("""SELECT json_extract(payload,'$.model_config_hash') FROM inputs
                              WHERE lane='zone' AND json_extract(payload,'$.model_config_hash')!='' LIMIT 1""").fetchone()
                            if row and value.model_config_hash != row[0]:
                                raise ValueError("zone model configuration changed; start a new segment")
                if self._seq != last:
                    for _ in self._rebuild():
                        pass
                digest = canonical_hash((digest,lane,stamp,published_at_ms,raw))
                seq = last+1
                self._db.execute("INSERT INTO inputs VALUES(?,?,?,?,?,?,?)",
                                 (seq,lane,stamp,value.revision,published_at_ms,raw,digest))
                if (old is not None or isinstance(value,Candle) and
                        any(self._last.get(k,-1)>=stamp for k in self._targets(value))):
                    frames = self._rebuild()
                elif isinstance(value,Candle):
                    frames = self._derive(value,seq,published_at_ms)
                else:
                    frames = ()
                for channel,frame in frames:
                    self._write_frame(channel,frame,seq,published_at_ms)
                if self._db.execute("SELECT count(*) FROM frames").fetchone()[0] > self.max_outputs:
                    raise ValueError("output revision capacity exhausted")
                self._seq = seq
                return TapeReceipt(self.segment,seq,digest)
            except BaseException:
                self._seq = -1
                raise

    def cutoff(self, decision_ms, *, perspective="as_known", receipt=None):
        clock(decision_ms)
        if perspective not in ("as_known","reconciled") or perspective=="as_known" and self.history_kind!="observed":
            raise CausalHistoryUnavailable("as_known requires observed publication history")
        row = self._db.execute("SELECT seq,digest FROM inputs WHERE pub<=? ORDER BY seq DESC LIMIT 1",
                               (decision_ms,)).fetchone() or (0,self.segment)
        if receipt is not None:
            actual = self._db.execute("SELECT digest FROM inputs WHERE seq=?",(receipt.sequence,)).fetchone()
            if (receipt.segment!=self.segment or receipt.sequence>row[0] or
                    (actual or ((self.segment,) if receipt.sequence==0 else ())) != (receipt.digest,)):
                raise ValueError("receipt does not identify this vintage")
            return receipt
        return TapeReceipt(self.segment,*row)

    def _check_reader(self,lane,receipt):
        actual = self._db.execute("SELECT digest FROM inputs WHERE seq=?",(receipt.sequence,)).fetchone()
        if receipt.segment != self.segment or (actual or ((self.segment,) if receipt.sequence == 0 else ())) != (receipt.digest,):
            raise ValueError("receipt does not identify this dataset")
        if lane not in self._models:
            raise ValueError("unknown detector lane")

    def zone_source_at(self, end_ms, receipt, *, snapshot_id=None, available_from_ms=0):
        """Latest source or the named frozen publication known by a specific episode open."""
        self._check_reader("sweep", receipt)
        fields = ("book", "source_type", "model_version", "config_hash", "model_config_hash", "price_basis",
                  "snapshot_id", "status", "revision", "effective_ms", "available_at_ms", "valid_until_ms")
        # SQLite extracts just the fixed provenance fields. Never materialize the cluster collection here.
        optional = ("bybit_listing_identity", "universe_snapshot_id")
        paths = ", ".join(f"'$.{field}'" for field in fields + optional)
        end = clock(end_ms)
        where = "lane='zone' AND stamp<=? AND seq<=?"
        params = [end, receipt.sequence]
        if snapshot_id is not None:
            # Range on inputs_lane_pub: include delivery delays, exclude later replacements.
            where += " AND pub BETWEEN ? AND ? AND json_extract(payload,'$.snapshot_id')=?"
            params.extend((clock(available_from_ms), end, snapshot_id))
        row = self._db.execute(f"SELECT json_extract(payload,{paths}) FROM inputs WHERE {where} "
                               "ORDER BY stamp DESC,rev DESC LIMIT 1", params).fetchone()
        if not row:
            return None
        return {key: value for key, value in zip(fields + optional, json.loads(row[0]))
                if key not in optional or value is not None}

    def latest(self,lane,end_ms,receipt):
        self._check_reader(lane,receipt)
        row = self._db.execute("""SELECT payload,pub FROM frames WHERE lane=? AND stamp<=? AND seq<=?
                                ORDER BY stamp DESC,seq DESC LIMIT 1""",(lane,end_ms,receipt.sequence)).fetchone()
        if row is None:
            return None
        frame = DetectorFrame.from_dict(json.loads(row[0]))
        return replace(frame,available_at_ms=max(frame.available_at_ms,row[1]))

    def history(self,lane,first_end_ms,end_ms,receipt):
        """Latest version per economic close visible at this exact source checkpoint."""
        self._check_reader(lane,receipt)
        rows = self._db.execute("""SELECT f.payload,f.pub FROM frames f WHERE lane=? AND stamp BETWEEN ? AND ?
          AND seq<=? AND NOT EXISTS (SELECT 1 FROM frames j WHERE j.lane=f.lane AND j.stamp=f.stamp
                                      AND j.seq>f.seq AND j.seq<=?) ORDER BY stamp""",
          (lane,first_end_ms,end_ms,receipt.sequence,receipt.sequence))
        for raw,pub in rows:
            frame = DetectorFrame.from_dict(json.loads(raw))
            yield replace(frame,available_at_ms=max(frame.available_at_ms,pub))

    def audit(self,*,after_sequence=0):
        for seq,pub,lane,eid,action,raw in self._db.execute("""SELECT c.seq,i.pub,c.lane,c.event_id,c.action,c.payload
          FROM changes c JOIN inputs i USING(seq) WHERE c.seq>? ORDER BY c.seq,c.lane,c.event_id""",(after_sequence,)):
            yield dict(sequence=seq,available_at_ms=pub,lane=lane,event_id=eid,action=action,event=json.loads(raw))

    def zone_version(self, effective_ms, revision):
        """Stored delivery of one snapshot revision for idempotent listener recovery."""
        row = self._db.execute("SELECT payload FROM inputs WHERE lane='zone' AND stamp=? AND rev=?",
                               (effective_ms,revision)).fetchone()
        return ZoneFrame.from_dict(json.loads(row[0])) if row else None

    def inputs(self):
        """Portable checkpoint/restart tape. Reingest into an empty identical segment in sequence order."""
        for lane,raw,pub in self._db.execute("SELECT lane,payload,pub FROM inputs ORDER BY seq"):
            cls = ZoneFrame if lane=="zone" else Candle
            yield cls.from_dict(json.loads(raw)),pub
