# Instructions agents — Plugins

Hérite de [AGENTS.md](../../AGENTS.md). Propriétaire [plugins](../../.agents/roles/plugins.md) : un plugin ou évolutions transversales. Production : uniquement cifereca.plugin_api ; besoin métier/API → core, intégration GTK générique → coreui. Aucun import privé, duplication ou correction hors rôle.

Traces : [contrat canonique](../../docs/LOGGING-CONTRACT.md) et [skill logging](../../.agents/skills/cifereca-logging/SKILL.md) applicables aux changements concernés. Événements et détails effectivement produits via contrats publics, aucune expurgation locale, cause/URL/status/message conservés ; seul rendu Diagnostics pseudonymise login/mot de passe. Exports bruts intacts, aucun upload automatique ni capture induite.
