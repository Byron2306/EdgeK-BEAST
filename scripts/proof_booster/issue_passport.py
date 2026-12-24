#!/usr/bin/env python3
"""Issue short-lived Agent Passport cookie value; secret comes only from environment."""
import argparse, json, os, sys
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[2]))
from app.kernel.proof_booster.passport import issue_passport
p=argparse.ArgumentParser(description=__doc__); p.add_argument("subject"); p.add_argument("audience",choices=["agent_session_create","agent_run_create"]); p.add_argument("--ttl",type=int,default=180); p.add_argument("--bind",default="",help="exact session ID for agent_run_create, or agent_id/objective for session create"); a=p.parse_args()
try:
    token=issue_passport(a.subject,a.audience,binding=a.bind,ttl_seconds=a.ttl)
    print(json.dumps({"cookie_name":"beast_passport","audience":a.audience,"ttl_seconds":max(1,min(a.ttl,900)),"cookie_value":token,"secure_cookie_header_example":"beast_passport=<value>; HttpOnly; Secure; SameSite=Strict"},sort_keys=True,indent=2))
except Exception as e:
    print(json.dumps({"ok":False,"error":str(e)})); raise SystemExit(1)
