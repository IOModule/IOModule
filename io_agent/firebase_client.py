"""Pure-Python Cloud Firestore v1 REST client for IO Agent.

Zero external binary/gRPC dependencies so it installs and runs cleanly on
Raspberry Pi Zero W (ARMv6), Zero 2 W, Pi 4, Pi 5, Linux Mint LMDE,
macOS Intel/ARM, and Windows 10/11.
"""

from __future__ import annotations

import json
import ssl
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import Any, Dict, List, Optional, Tuple

from .firebase_config import FIREBASE_CONFIG


def _encode_value(value: Any) -> Dict[str, Any]:
    """Encode a Python value into a Firestore REST Value object."""
    if value is None:
        return {"nullValue": None}
    if isinstance(value, bool):
        return {"booleanValue": value}
    if isinstance(value, int):
        return {"integerValue": str(value)}
    if isinstance(value, float):
        return {"doubleValue": value}
    if isinstance(value, str):
        return {"stringValue": value}
    if isinstance(value, dict):
        return {
            "mapValue": {
                "fields": {str(k): _encode_value(v) for k, v in value.items()}
            }
        }
    if isinstance(value, (list, tuple)):
        return {
            "arrayValue": {
                "values": [_encode_value(item) for item in value]
            }
        }
    return {"stringValue": str(value)}


def _decode_value(obj: Dict[str, Any]) -> Any:
    """Decode a Firestore REST Value object back into a Python value."""
    if "nullValue" in obj:
        return None
    if "booleanValue" in obj:
        return bool(obj["booleanValue"])
    if "integerValue" in obj:
        try:
            return int(obj["integerValue"])
        except (TypeError, ValueError):
            return 0
    if "doubleValue" in obj:
        try:
            return float(obj["doubleValue"])
        except (TypeError, ValueError):
            return 0.0
    if "stringValue" in obj:
        return str(obj["stringValue"])
    if "timestampValue" in obj:
        return str(obj["timestampValue"])
    if "mapValue" in obj:
        fields = obj["mapValue"].get("fields", {})
        return {k: _decode_value(v) for k, v in fields.items()}
    if "arrayValue" in obj:
        values = obj["arrayValue"].get("values", [])
        return [_decode_value(v) for v in values]
    return None


def encode_document(data: Dict[str, Any]) -> Dict[str, Any]:
    return {"fields": {str(k): _encode_value(v) for k, v in data.items()}}


def decode_document(doc: Dict[str, Any]) -> Dict[str, Any]:
    fields = doc.get("fields", {})
    out = {k: _decode_value(v) for k, v in fields.items()}
    name = doc.get("name", "")
    if name:
        out["_doc_id"] = name.rsplit("/", 1)[-1]
    return out


class FirestoreError(Exception):
    """Raised when a Firestore REST request fails."""

    def __init__(self, message: str, status: int = 0):
        super().__init__(message)
        self.status = status


class FirestoreClient:
    """Lightweight Cloud Firestore REST client with optional Anonymous Auth."""

    def __init__(
        self,
        firebase_config: Optional[Dict[str, str]] = None,
        timeout: float = 10.0,
    ) -> None:
        cfg = firebase_config or FIREBASE_CONFIG
        self.api_key: str = cfg["apiKey"]
        self.project_id: str = cfg["projectId"]
        self.timeout = timeout
        self.base_url = (
            f"https://firestore.googleapis.com/v1/projects/{self.project_id}"
            f"/databases/(default)/documents"
        )
        self._id_token: Optional[str] = None
        self._token_expiry: float = 0.0
        self._anon_auth_disabled: bool = False
        self._ssl_ctx = ssl.create_default_context()
        self.last_error: Optional[str] = None

    def _try_anonymous_auth(self) -> Optional[str]:
        """Try Firebase Anonymous Auth if enabled; silently skip if disabled."""
        if self._anon_auth_disabled:
            return None
        now = time.time()
        if self._id_token and now < self._token_expiry - 60:
            return self._id_token
        url = (
            "https://identitytoolkit.googleapis.com/v1/accounts:signUp"
            f"?key={urllib.parse.quote(self.api_key)}"
        )
        req = urllib.request.Request(
            url,
            data=json.dumps({"returnSecureToken": True}).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=self.timeout, context=self._ssl_ctx) as resp:
                payload = json.loads(resp.read().decode("utf-8"))
                self._id_token = payload.get("idToken")
                expires_in = int(payload.get("expiresIn", 3600))
                self._token_expiry = now + expires_in
                return self._id_token
        except urllib.error.HTTPError as exc:
            # 400 ADMIN_RESTRICTED_OPERATION means Anonymous Auth is not enabled;
            # fall back to API-key-only Firestore access without retrying every call.
            if exc.code in (400, 403):
                self._anon_auth_disabled = True
            return None
        except Exception:
            return None

    def _request(
        self,
        method: str,
        path: str,
        body: Optional[Dict[str, Any]] = None,
        params: Optional[Dict[str, Any]] = None,
    ) -> Any:
        query: List[Tuple[str, str]] = [("key", self.api_key)]
        if params:
            for k, v in params.items():
                if isinstance(v, list):
                    for item in v:
                        query.append((k, str(item)))
                elif v is not None:
                    query.append((k, str(v)))
        qs = urllib.parse.urlencode(query)
        if path.startswith(":"):
            url = f"{self.base_url}{path}?{qs}"
        else:
            clean_path = path.lstrip("/")
            url = f"{self.base_url}/{clean_path}?{qs}" if clean_path else f"{self.base_url}?{qs}"

        headers = {"Content-Type": "application/json", "Accept": "application/json"}
        token = self._try_anonymous_auth()
        if token:
            headers["Authorization"] = f"Bearer {token}"

        data_bytes = json.dumps(body).encode("utf-8") if body is not None else None
        req = urllib.request.Request(url, data=data_bytes, headers=headers, method=method)
        try:
            with urllib.request.urlopen(req, timeout=self.timeout, context=self._ssl_ctx) as resp:
                raw = resp.read().decode("utf-8")
                self.last_error = None
                return json.loads(raw) if raw.strip() else {}
        except urllib.error.HTTPError as exc:
            err_body = ""
            try:
                err_body = exc.read().decode("utf-8", errors="replace")
            except Exception:
                pass
            self.last_error = f"HTTP {exc.code}: {err_body[:240]}"
            raise FirestoreError(self.last_error, status=exc.code) from exc
        except Exception as exc:
            self.last_error = str(exc)
            raise FirestoreError(str(exc), status=0) from exc

    def set_document(
        self,
        collection: str,
        doc_id: str,
        data: Dict[str, Any],
        merge: bool = False,
    ) -> Dict[str, Any]:
        """Create or overwrite (or merge) a document at collection/doc_id."""
        params: Dict[str, Any] = {}
        if merge and data:
            params["updateMask.fieldPaths"] = list(data.keys())
        resp = self._request(
            "PATCH",
            f"{collection}/{urllib.parse.quote(doc_id, safe='')}",
            body=encode_document(data),
            params=params,
        )
        return decode_document(resp)

    def add_document(
        self,
        collection: str,
        data: Dict[str, Any],
        doc_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Add a document to a collection (auto ID if doc_id is omitted)."""
        if doc_id:
            return self.set_document(collection, doc_id, data)
        resp = self._request(
            "POST",
            collection,
            body=encode_document(data),
        )
        return decode_document(resp)

    def get_document(self, collection: str, doc_id: str) -> Optional[Dict[str, Any]]:
        try:
            resp = self._request(
                "GET",
                f"{collection}/{urllib.parse.quote(doc_id, safe='')}",
            )
            return decode_document(resp)
        except FirestoreError as exc:
            if exc.status == 404:
                return None
            raise

    def list_documents(
        self,
        collection: str,
        page_size: int = 100,
    ) -> List[Dict[str, Any]]:
        """List documents in a Firestore collection."""
        docs: List[Dict[str, Any]] = []
        page_token: Optional[str] = None
        while True:
            params: Dict[str, Any] = {"pageSize": page_size}
            if page_token:
                params["pageToken"] = page_token
            resp = self._request("GET", collection, params=params)
            for doc in resp.get("documents", []):
                docs.append(decode_document(doc))
            page_token = resp.get("nextPageToken")
            if not page_token or len(docs) >= 300:
                break
        return docs

    def _run_structured_query(
        self,
        collection: str,
        field: str,
        op: str,
        value: Any,
        direction: str = "ASCENDING",
        limit: int = 100,
    ) -> List[Dict[str, Any]]:
        """Run a single-field Firestore structuredQuery (uses automatic indexes)."""
        body = {
            "structuredQuery": {
                "from": [{"collectionId": collection}],
                "where": {
                    "fieldFilter": {
                        "field": {"fieldPath": field},
                        "op": op,
                        "value": _encode_value(value),
                    }
                },
                "orderBy": [
                    {"field": {"fieldPath": field}, "direction": direction}
                ],
                "limit": int(limit),
            }
        }
        resp = self._request("POST", ":runQuery", body=body)
        if not isinstance(resp, list):
            return []
        docs: List[Dict[str, Any]] = []
        for entry in resp:
            doc = entry.get("document")
            if doc:
                docs.append(decode_document(doc))
        return docs

    def query_since(
        self,
        collection: str,
        field: str,
        min_value: int,
        limit: int = 100,
    ) -> List[Dict[str, Any]]:
        """Fetch only documents where field > min_value (saves Firebase read quota)."""
        return self._run_structured_query(
            collection=collection,
            field=field,
            op="GREATER_THAN",
            value=int(min_value),
            direction="ASCENDING",
            limit=limit,
        )

    def query_older_than(
        self,
        collection: str,
        field: str,
        max_value: int,
        limit: int = 50,
    ) -> List[Dict[str, Any]]:
        """Fetch expired documents where field < max_value for automatic cleanup."""
        return self._run_structured_query(
            collection=collection,
            field=field,
            op="LESS_THAN",
            value=int(max_value),
            direction="ASCENDING",
            limit=limit,
        )

    def delete_document(self, collection: str, doc_id: str) -> None:
        self._request(
            "DELETE",
            f"{collection}/{urllib.parse.quote(doc_id, safe='')}",
        )
