# Instructions agents — Core et CoreUI

Hérite de [AGENTS.md](../../AGENTS.md).

- [core](../../.agents/roles/core.md) : moteur, services, données, API/brokers, framework plugins et CLI headless.
- [coreui](../../.agents/roles/coreui.md) : client GTK/libadwaita, gui/, builtin_ui/, navigation et contrats UI.

Rôles distincts, un pilote par résolution ; à priorité égale métier avant UI. CoreUI et CLI consomment les contrats Core ; aucune nouvelle dépendance du moteur envers GTK ou état de fenêtre, ni writer/droit métier client. Aucun protocole fournisseur dans Core/CoreUI ; handoff Plugins si nécessaire. Coordonner contrats et PR partagés, pas de séparation physique présumée.

Journalisation : [contrat canonique](../../docs/LOGGING-CONTRACT.md) et [skill](../../.agents/skills/cifereca-logging/SKILL.md) applicables aux modifications concernées ; règle brute de la racine, seul rendu Diagnostics login/mot de passe pseudonymisés. L'état historique n'est pas réputé conforme.
