"""Exercise exact removal/lost replies on a real isolated waiting worker."""

from __future__ import annotations

import argparse
import json
import re
import subprocess
import uuid
from collections.abc import Sequence
from typing import Any

URL = "postgresql+psycopg://advance_screening@127.0.0.1:1/advance_screening?sslmode=verify-full&connect_timeout=1"
INSIDE = r"""
import hashlib,json,time
from pathlib import Path
from advance_screening.installation_activation import digest
from advance_screening.installation_client import reserve_root
from advance_screening.installation_container_logs import capture
from advance_screening.installation_docker import Docker
from advance_screening.installation_handover import preserve
from advance_screening.installation_inventory import container
from advance_screening.installation_lifecycle import Lifecycle
from advance_screening.installation_retirement import remove_one,snapshot
from advance_screening.installation_scope import ROLES
v=json.loads(input()); d=Docker(v['project'],v['installation'],v['daemon'])
generation='c'*64; source_name=v['project']+'-worker'; ident=None
root=reserve_root(Path('/var/lib/aelev-installation')/('b'*64),'installer-control',v['installation'])
labels={**d.labels('advance-screening-worker'),'com.docker.compose.project':d.project,
 'com.docker.compose.service':'advance-screening-worker','com.docker.compose.config-hash':'a'*64}
args=['create','--name',source_name,'--network','none','--read-only','--cap-drop','ALL',
 '--security-opt','no-new-privileges:true','--memory','256m','--pids-limit','64',
 '--tmpfs','/tmp:size=16m,mode=1777','--restart','no',
 '--env','AELEV_ASC_MODE=SERVICE','--env','AELEV_ASC_DATABASE_URL_FILE=/run/secrets/database/url',
 '--env','AELEV_ASC_HEALTH_ROLE=worker',
 '--mount','type=volume,source='+v['database']+',target=/run/secrets/database,readonly']
for k,value in labels.items(): args+=['--label',k+'='+value]
try:
 ident=d._execute([*args,'--entrypoint','python',v['image'],'-m','advance_screening.runtime','worker'],None).decode().strip()
 d._execute(['container','start',ident],None)
 deadline=time.monotonic()+45
 while time.monotonic()<deadline:
  current=d.inspect('container',ident);assert current and current['State']['Running']
  try:
   d._execute(['exec',ident,'python','-I','-S',
    '/opt/aelev/src/advance_screening/health_signal.py'],None)
  except ValueError:pass
  else:break
  time.sleep(.2)
 else: raise ValueError('ASC_INSTALL_FIXTURE_START_DEADLINE')
 d._execute(['container','stop','--time','10',ident],None)
 raw=d.inspect('container',ident);assert raw and raw['State']['ExitCode']==0
 old=container(raw,{'role':'worker','container_id':ident,'image_id':v['image']},d.project,stopped=True)
 old.update(finished_at=raw['State']['FinishedAt'],config_hash='a'*64)
 d.rename_predecessor(old,generation)
 # The other roles are synthetic: this proves the real one-role primitive,
 # not the nine-role SQL/model/recovery preflight of the public coordinator.
 stopped={r:{**old,'role':r,'name':('/'+source_name if r=='worker'
  else '/'+d.project+'-'+r)} for r in ROLES}
 services={'advance-screening-'+r:{'image':v['image'],
  'container_name':stopped[r]['name'].lstrip('/'),'read_only':True,'restart':'no',
  'labels':{**d.labels('advance-screening-'+r),'io.aelev.deployment':generation}}
  for r in ROLES}
 recipe={'services':services,'volumes':{},'networks':{}}
 preserve(root/'runtime.compose.json',recipe)
 actor=Lifecycle(d,root,v['daemon'],generation,recipe,stopped,{'status-data':{},'telemetry-data':{}})
 protection={'owner':'advance-screening','schema_version':1,'installation_id':v['installation'],
  'project':d.project,'daemon_id':v['daemon'],'generation':generation,'recipe_sha256':actor.sha256,
  'archives_sha256':'f'*64,'activation_sha256':root.name,
  'rollback_images':{r:v['image'] for r in ROLES}}
 preserve(root/'retirement-selection.json',protection)
 journal=actor.journal('worker','retirement')
 logs=capture(ident,journal.root/'docker-logs-1.bin',deadline=time.monotonic()+30)
 proof={'owner':'advance-screening','schema_version':1,'generation':generation,
  'predecessor':old,'protection_sha256':digest(protection),'logs':logs}
 def save(_):preserve(journal.root/'preserved.json',proof)
 def saved():
  if not (journal.root/'preserved.json').exists():return False
  snapshot(actor,'worker');return True
 actor.phase(journal,'configuration',save,saved)
 original=d._execute;calls=[];dispatched=[]
 def execute(args,payload):
  if list(args[:2])==['container','rm']:
   assert args==['container','rm',ident];calls.append(ident)
   if len(calls)==1 and v['mode']=='before':
    raise ValueError('ASC_INSTALL_DOCKER_DEADLINE')
   result=original(args,payload);dispatched.append(ident)
   if len(calls)==1:raise ValueError('ASC_INSTALL_DOCKER_DEADLINE')
   return result
  return original(args,payload)
 d._execute=execute
 try:remove_one(actor,'worker')
 except ValueError as error:assert str(error)=='ASC_INSTALL_DOCKER_DEADLINE'
 else:raise AssertionError('lost response was not simulated')
 remove_one(actor,'worker');remove_one(actor,'worker')
 assert d.inspect('container',ident) is None and len(dispatched)==1
 assert len(calls)==(2 if v['mode']=='before' else 1)
 assert Path('/fixture-db/url').read_text()==v['url']
 assert snapshot(actor,'worker')==proof
 with journal.exclusive():assert journal.records[-1]['result']=='COMPLETE'
 ident=None
 print(json.dumps({'mode':v['mode'],'actual_removals':len(dispatched),'dispatch_attempts':len(calls),
  'own_intent_reconciled':True,'logs_and_database_fixture_preserved':True,
  'working_runtime_targeted':False,'queue_resumed':False}))
finally:
 if ident is not None:
  current=d.inspect('container',ident)
  if current is not None:
   assert current['Config']['Labels']['io.aelev.installation']==v['installation']
   cleanup=locals().get('original',d._execute)
   if current['State']['Running']:
    cleanup(['container','stop','--time','10',ident],None)
   cleanup(['container','rm',ident],None)
"""


def prove(endpoint: str, daemon: str, image: str) -> list[dict[str, Any]]:
    if (
        not endpoint.startswith("unix:///")
        or re.fullmatch(r"sha256:[a-f0-9]{64}", image) is None
    ):
        raise ValueError("LOCAL_IMMUTABLE_FIXTURE_REQUIRED")
    command = ["docker", "--host", endpoint]

    def execute(args: Sequence[str], payload: bytes | None = None) -> bytes:
        result = subprocess.run(
            [*command, *args], input=payload, capture_output=True, timeout=180
        )
        if result.returncode:
            raise ValueError("ASC_INSTALL_DOCKER_OPERATION_FAILED")
        return result.stdout

    from advance_screening.installation_docker import Docker

    results: list[dict[str, Any]] = []
    for mode in ("before", "after"):
        project, identity = "asc-retire-journal-" + uuid.uuid4().hex[:10], str(
            uuid.uuid4()
        )
        owner = Docker(project, identity, daemon, executor=execute)
        volumes: list[tuple[str, str]] = []
        try:
            for role in ("operator", "database-fixture"):
                volumes.append((owner.volume(role), role))
            operator, database = volumes[0][0], volumes[1][0]
            base = [
                "run",
                "--rm",
                "--network",
                "none",
                "--read-only",
                "--cap-drop",
                "ALL",
                "--security-opt",
                "no-new-privileges:true",
                "--user",
                "0:0",
                "--memory",
                "256m",
                "--pids-limit",
                "64",
                "--entrypoint",
                "python",
            ]
            execute(
                [
                    *base,
                    "--mount",
                    "type=volume,source=" + database + ",target=/fixture",
                    image,
                    "-c",
                    "from pathlib import Path;import sys;"
                    "p=Path('/fixture');p.chmod(0o755);"
                    "q=p/'url';q.write_text(sys.argv[1]);q.chmod(0o644)",
                    URL,
                ]
            )
            result = execute(
                [
                    *base[:-2],
                    "--tmpfs",
                    "/tmp:size=16m,mode=1777",
                    "-i",
                    "--mount",
                    "type=bind,source=/var/run/docker.sock,target=/var/run/docker.sock",
                    "--mount",
                    "type=volume,source="
                    + operator
                    + ",target=/var/lib/aelev-installation",
                    "--mount",
                    "type=volume,source=" + database + ",target=/fixture-db,readonly",
                    "--entrypoint",
                    "python",
                    image,
                    "-c",
                    INSIDE,
                ],
                json.dumps(
                    {
                        "project": project,
                        "installation": identity,
                        "daemon": daemon,
                        "image": image,
                        "database": database,
                        "mode": mode,
                        "url": URL,
                    }
                ).encode(),
            )
            results.append(json.loads(result))
        finally:
            for volume, role in reversed(volumes):
                owner.require_owned("volume", volume, role)
                assert not owner.volume_consumers(volume)
                execute(["volume", "rm", volume])
    return results


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--endpoint", required=True)
    parser.add_argument("--daemon-id", required=True)
    parser.add_argument("--image", required=True)
    args = parser.parse_args()
    print(json.dumps(prove(args.endpoint, args.daemon_id, args.image), sort_keys=True))
