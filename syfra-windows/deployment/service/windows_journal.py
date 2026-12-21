"""Import fixed supervisor events only. Never expose arbitrary child output in the UI."""
import json


def system_journal(journal, root, live, runtime):
    path = root.parent/"logs/supervisor.jsonl"
    try:
        with path.open("rb") as stream:
            for line in stream:
                if not line.endswith(b"\n"):
                    break
                item = json.loads(line)
                if "at" not in item:
                    continue
                if item.get("event") == "supervisor_failure":
                    message = "Falha no Supervisor. Confira a recuperação do serviço no Windows."
                elif item.get("event") == "exit" and item.get("code"):
                    message = "Worker interrompido. Confira o estado e a próxima tentativa."
                else:
                    continue
                journal.event(str(item["at"]),item["at"],"Supervisor","error","service_journal",message)
    except (OSError, ValueError):
        journal.unavailable.add("SyfraSupervisor")
