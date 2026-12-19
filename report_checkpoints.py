import json
import os
from dataclasses import fields
from datetime import date


class BatchCheckpoints:
    def __init__(self, day, phase, expiration, read, write, row_types):
        self.day = day
        self.phase = phase
        self.expiration = expiration
        self.read = read
        self.write = write
        self.row_types = row_types
        self.enabled = True
        self.reused = 0
        self.before_compute = None

    def encode(self, value):
        if isinstance(value, date):
            return {"$date": value.isoformat()}
        name = type(value).__name__
        if self.row_types.get(name) is type(value):
            return {"$row": name, "fields": {f.name: getattr(value, f.name) for f in fields(value)}}
        raise TypeError(f"Unsupported checkpoint value: {name}")

    def decode(self, value):
        if set(value) == {"$date"}:
            return date.fromisoformat(value["$date"])
        if set(value) == {"$row", "fields"}:
            return self.row_types[value["$row"]](**value["fields"])
        return value

    def run(self, stage, index, symbols, compute, *, context=None):
        # Reuse one slot per weekday so storage stays bounded. The full date
        # and symbol list must match before a result is eligible for reuse.
        key = f"options-report/v1/{self.day.weekday()}/{self.phase}/{stage}/{index}.json"
        identity = [self.day.isoformat(), self.expiration.isoformat(), list(symbols)]
        if context is not None:
            identity.append(context)
        if self.enabled:
            raw = self.access(self.read, key)
            if raw:
                try:
                    payload = json.loads(raw, object_hook=self.decode)
                    rows = payload["rows"]
                    if payload["identity"] == identity and isinstance(rows, list) and len(rows) == len(symbols):
                        self.reused += 1
                        print(f"options_report_checkpoint reused {stage} batch {index}", flush=True)
                        return rows
                except (TypeError, ValueError, KeyError):
                    pass

        if self.before_compute:
            self.before_compute()
        rows = compute()
        if self.enabled:
            raw = json.dumps({"identity": identity, "rows": rows}, default=self.encode).encode()
            self.access(self.write, key, raw)
        return rows

    def access(self, operation, *args):
        try:
            return operation(*args)
        except Exception as exc:
            # Storage outages must not prevent a regular scan and publish.
            self.enabled = False
            print(f"options_report_checkpoint unavailable ({type(exc).__name__})", flush=True)
            return None


def private_blob_checkpoints(day, phase, expiration, row_types):
    if not any(os.environ.get(name) for name in (
        "BLOB_STORE_ID", "BLOB_READ_WRITE_TOKEN", "VERCEL_BLOB_READ_WRITE_TOKEN"
    )):
        print("options_report_checkpoint store not connected", flush=True)
        return None

    from vercel.blob import BlobNotFoundError, sync as blob

    def read(key):
        try:
            return blob.get_blob(key, access="private").body
        except BlobNotFoundError:
            return None

    def write(key, body):
        blob.put_blob(key, body, access="private", content_type="application/json",
                      allow_overwrite=True, cache_control_max_age=60)

    return BatchCheckpoints(day, phase, expiration, read, write,
                            {row_type.__name__: row_type for row_type in row_types})
