#!/usr/bin/env python3
"""Optional cloudemu ADF probe. Skips cleanly when endpoint absent.

cloudemu (checked v2.15.1) implements Microsoft.DataFactory/factories
CRUD but returns 404 "data factory sub-resource is not supported" for
pipelines/createRun/pipelineruns/queryPipelineRuns. This harness proves
that boundary; it does NOT validate ADF pipeline-run shapes.
Env: CLOUDEMU_AZURE_ENDPOINT (default https://127.0.0.1:4568)
"""
import json, os, ssl, sys, urllib.error, urllib.request

BASE = os.environ.get("CLOUDEMU_AZURE_ENDPOINT", "https://127.0.0.1:4568")
SUB = "00000000-0000-0000-0000-000000000000"
CTX = ssl._create_unverified_context()

def req(method, path, body=None):
    r = urllib.request.Request(BASE + path, method=method,
        data=json.dumps(body).encode() if body is not None else None,
        headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(r, context=CTX, timeout=10) as x:
            raw = x.read(); return x.status, json.loads(raw or b"{}")
    except urllib.error.HTTPError as e:
        raw = e.read()
        try: return e.code, json.loads(raw or b"{}")
        except Exception: return e.code, {"raw": raw.decode(errors="replace")}

def main():
    require = "--require" in sys.argv
    try:
        s, _ = req("GET", "/_cloudemu/health")
        assert s == 200
    except Exception as exc:
        print(f"SKIP cloudemu not reachable at {BASE}: {exc}")
        return 1 if require else 0
    rg, fac = "rg-ledger-test", "adf-ledger-test"
    s, out = req("PUT", f"/subscriptions/{SUB}/resourcegroups/{rg}?api-version=2021-04-01", {"location": "eastus"})
    assert s in (200, 201), (s, out)
    s, out = req("PUT", f"/subscriptions/{SUB}/resourceGroups/{rg}/providers/Microsoft.DataFactory/factories/{fac}?api-version=2018-06-01",
                 {"location": "eastus", "identity": {"type": "SystemAssigned"}})
    assert s in (200, 201) and out["properties"]["provisioningState"] == "Succeeded", (s, out)
    print("factory create/get: OK (provisioningState=Succeeded)")
    unsupported = []
    for name, method, path, body in [
        ("pipeline_put", "PUT", f"/subscriptions/{SUB}/resourceGroups/{rg}/providers/Microsoft.DataFactory/factories/{fac}/pipelines/pl-ok?api-version=2018-06-01", {"properties": {"activities": []}}),
        ("create_run", "POST", f"/subscriptions/{SUB}/resourceGroups/{rg}/providers/Microsoft.DataFactory/factories/{fac}/pipelines/pl-ok/createRun?api-version=2018-06-01", {}),
        ("pipeline_run_get", "GET", f"/subscriptions/{SUB}/resourceGroups/{rg}/providers/Microsoft.DataFactory/factories/{fac}/pipelineruns/x?api-version=2018-06-01", None),
        ("query_pipeline_runs", "POST", f"/subscriptions/{SUB}/resourceGroups/{rg}/providers/Microsoft.DataFactory/factories/{fac}/queryPipelineRuns?api-version=2018-06-01", {}),
        ("pipeline_run_cancel", "POST", f"/subscriptions/{SUB}/resourceGroups/{rg}/providers/Microsoft.DataFactory/factories/{fac}/pipelineruns/x/cancel?api-version=2018-06-01", {}),
    ]:
        s, out = req(method, path, body)
        msg = (out.get("error") or {}).get("message", "")
        print(f"{name}: HTTP {s} {msg}")
        if s == 404 and "sub-resource is not supported" in msg:
            unsupported.append(name)
    if unsupported:
        print(f"ADF sub-resources unsupported in cloudemu: {unsupported}")
        print("Verdict: factory CRUD only; pipeline-run shapes NOT validated.")
    else:
        print("Verdict: sub-resources responded; re-check docs/emulator-testing.md")
    return 0

if __name__ == "__main__":
    raise SystemExit(main())
