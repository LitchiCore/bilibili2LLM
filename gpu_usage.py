import os,subprocess
def monitor(done,values):
    while not done.wait(.25):
        try:
            table=subprocess.check_output(["/usr/bin/nvidia-smi","--query-compute-apps=pid,used_memory",
                "--format=csv,noheader,nounits"],text=True,timeout=2,stderr=subprocess.DEVNULL)
            for line in table.splitlines():
                pid,mb=line.split(",")
                if int(pid)==os.getpid(): values.append(int(mb))
        except (OSError,ValueError,subprocess.SubprocessError): pass

