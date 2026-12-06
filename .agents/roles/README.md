# Profils de rôles agents

[Index d'autorité Core/plugins](../../docs/PROVIDER-DOCUMENT-AUTHORITY.md) : cible, ABI installée, historique distincts. [Règles communes](../../AGENTS.md) ; [livraison](../../docs/AGENT-DELIVERY-POLICY.md).

| Rôle | Mission |
| --- | --- |
| [backlog](backlog.md) | Analyse, ticketing, allocation uniquement |
| [core](core.md) | Moteur, données, API et CLI headless |
| [coreui](coreui.md) | Client GTK et contrats de présentation |
| [plugins](plugins.md) | Plugins fonctionnels et protocoles |
| [ux](ux.md) | Simulation, exploration, propositions UX |
| [cicd](cicd.md) | Harnais, packaging, gates, réception/fusion |
| [focus](focus.md) | Orchestration de rôles, jamais UX |

Lire le profil concerné, les AGENTS locaux et les contrats/skills applicables ; pas tous les profils systématiquement. Les frontières et priorités de la racine prévalent, y compris après « next », « next max », « go », « termine ». En rôle classique, seul un ordre explicite change de rôle. Focus adopte un rôle à chaque étape ; pas de fusion hors cicd, y compris sous Focus, et aucune release implicite. Les allocations et exclusions actives restent opposables. Pas de recette humaine par défaut ; voir la politique de livraison. Journalisation et credentials : règle commune et contrat spécialisé, sans expurgation générique.
