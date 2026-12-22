"""Run locally as root on the deployment host. No remote administration endpoints."""
import argparse, getpass, os, sqlite3, subprocess
from pathlib import Path
from argon2 import PasswordHasher
def ctl(*args):
    subprocess.run(["systemctl",*args],check=True)
def revoke():
    with sqlite3.connect("/var/lib/vision-api/grants.sqlite") as db:
        db.execute("DELETE FROM grants")
def clear():
    from observation import prune
    prune(Path("/var/cache/vision-media"),clear=True)
def main():
    os.umask(0o077)
    parser=argparse.ArgumentParser()
    parser.add_argument("action",choices=("revoke","password","clear","logout"))
    parser.add_argument("--account",choices=("owner","assistant"),default="owner")
    args=parser.parse_args()
    if os.getuid()!=0: raise SystemExit("sudo required")
    if args.action=="password":
        pw=getpass.getpass("New bilibili2LLM password (>= 20 chars): ")
        if len(pw)<20 or pw!=getpass.getpass("Repeat: "): raise SystemExit("Invalid or mismatched password")
        tmp=Path("/etc/vision/auth.new")
        tmp.write_text("VISION_HASH="+PasswordHasher().hash(pw)+"\n")
        tmp.replace("/etc/vision/auth.env")
        Path("/etc/vision/owner").unlink(missing_ok=True)
    if args.action in ("revoke","password"):
        ctl("stop","bilibili2LLM-api")
        try: revoke()
        finally: ctl("start","bilibili2LLM-api")
    else:
        ctl("stop","bilibili2LLM-media")
        try:
            clear()
            if args.action=="logout":
                import profiles
                profiles.path(args.account).unlink(missing_ok=True)
        finally: ctl("start","bilibili2LLM-media")
if __name__=="__main__": main()

