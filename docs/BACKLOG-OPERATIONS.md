# Backlog — capitalisation autonome

**Statut : implémentation préparée, désactivée par défaut.** Les variables GitHub et le secret Mistral sont requis avant tout pilote. Ce runbook est la seule procédure Backlog courante ; les anciens `BACKLOG-*.md` sont des reçus et conceptions historiques, pas des instructions actives.

## Principe

Un ticket clos éligible suit une machine d'état unique :

`COLLECTED → SUMMARIZED → COMPACTED → PURGE_START → PURGED`

`PARTIAL` conserve le staging pour le passage suivant. `DEFERRED` conserve le ticket et le staging sans compactage. `SKIPPED` ne modifie pas le ticket.

1. Snapshot public exact, empreintes et garde des références actives.
2. Staging Git orphelin vérifié depuis un stockage neuf.
3. Synthèse Mistral visible, structurée et sourcée sur le ticket.
4. Compactage déterministe avec lien vers cette synthèse.
5. Vérification intégrale puis suppression de la ref transitoire.
6. Reçu `PURGED` ; la suppression d'une ref ne prouve pas l'effacement physique GitHub.

Le commentaire d'état porte un marqueur déterministe ticket + manifeste. Après un crash, il est relu et réutilisé ; une synthèse déjà publiée n'est pas recréée. Une divergence de texte, de métadonnées, de ref ou de main arrête le ticket.

Les gardes de références sont refaites juste avant le compactage et `main` est revérifié avant la purge. GitHub n'offre toutefois pas de compare-and-swap REST atomique sur les issues : une fenêtre concurrente résiduelle subsiste entre la garde et les écritures. Un `SKIPPED` pour référence active n'est reconsidéré qu'après une nouvelle version du ticket ou un dispatch manuel.

## Bornes

- Mistral `mistral-small-latest`, appel direct Chat Completions depuis Actions ; pas de Vibe ou de contrôleur externe.
- Texte source découpé en chunks de 100 000 octets maximum, 32 chunks et 40 appels maximum par ticket.
- Budget conservatoire par ticket : 262 144 tokens d'entrée et 16 000 tokens de sortie estimés, retries compris.
- Toute couverture incomplète, URL inventée, sortie invalide ou dépassement produit `DEFERRED`, sans compactage.
- Huit mutations de texte maximum par passage ; 600 appels GitHub maximum par job ; trois tickets maximum par balayage automatique.
- Le balayage initial exige un timestamp dans les sept derniers jours. Aucun replay du stock historique n'est implicite.
- Prix unitaires utilisés pour les reçus : 0,15 USD/M tokens d'entrée et 0,60 USD/M de sortie. Le résultat distingue l'usage réel rapporté par les réponses Mistral du budget conservatoire consommé par les retries ; une réponse en échec peut donc avoir un coût non mesuré.

## Modes

| Mode | Effet | Autorisation |
|---|---|---|
| `preview` | Lecture du ticket, du staging et estimation des chunks | Dispatch `pzia`, permissions read |
| `pilot` | Cycle complet ; reprise de #8545 seulement parmi les anciens stagings | `BACKLOG_CAPITALIZATION_PILOT_ENABLED=true`, switch général à `false` |
| `existing-purge` | Purge de #615 ou #8164 après vérification du document et de `UNIT_DONE` | Même garde pilote, numéro exact |
| `auto` | Ticket de l'événement `issues.closed` ou file recente du schedule | `BACKLOG_CAPITALIZATION_ENABLED=true`, pilote false |
| `docs` | Agrège les synthèses marquées et ouvre une PR brouillon | Switch général et `BACKLOG_CAPITALIZATION_DOCS_ENABLED=true` |

Le workflow `.github/workflows/backlog-capitalization.yml` partage le groupe de concurrence `backlog-compaction` avec l'ancien writer. Tous les anciens switches doivent être absents ou `false` avant pilote ou activation :

- `BACKLOG_NIGHTLY_ENABLED`, `BACKLOG_NIGHTLY_PROBE_ENABLED` ;
- `BACKLOG_STOCK_ENABLED`, `BACKLOG_STOCK_PURGE_ENABLED` ;
- `BACKLOG_UNIT_ENABLED`, `BACKLOG_LEGACY_3205_ENABLED` ;
- `BACKLOG_FLOW_CURSOR_ENABLED`, `BACKLOG_FLOW_COMPACTION_ENABLED`, `BACKLOG_FLOW_PURGE_ENABLED`, `BACKLOG_FLOW_V1_8542_ENABLED`.

## Exploitation

Prérequis manuels :

1. Fusionner la PR après CI.
2. Créer le secret Actions `MISTRAL_API_KEY` sans le communiquer dans un ticket ou un journal.
3. Désactiver les switches historiques ci-dessus.
4. Pour le pilote, poser `BACKLOG_CAPITALIZATION_PILOT_ENABLED=true` et laisser le switch général false.
5. Dispatcher `preview`, puis `pilot` sur le ticket synthétique public et sur #8545. #8545 peut nécessiter un second dispatch si son lot est `PARTIAL`.
6. Dispatcher `existing-purge` séparément sur #615 puis #8164 après vérification des documents de domaine.
7. Après un double pilote réussi, remettre le switch pilote à false, poser `BACKLOG_CAPITALIZATION_SINCE` à un timestamp UTC récent et activer `BACKLOG_CAPITALIZATION_ENABLED=true`.
8. Poser `BACKLOG_CAPITALIZATION_DOCS_ENABLED=true` pour la PR documentaire hebdomadaire, puis relire et fusionner chaque PR après CI.

Le curseur `staging/backlog/capitalization-cursor-v1` conserve `since`, les IDs `pending`, les retries et les observations récentes. Il est écrit par compare-and-swap Git avant le traitement de la file puis après chaque résultat. Une interruption ne fait pas perdre la file.

## Stagings existants

| Réf | Décision |
|---|---|
| #8545 | Reprise pilote autorisée, synthèse requise avant de terminer |
| #615 | Document `backlog/capitalizations/ux.md` requis, puis purge explicite |
| #8164 | Document `backlog/capitalizations/coreui.md` requis, puis purge explicite |
| #874, #3205, #8418 | Protégés, exclus de tous les modes automatiques et du mode existing-purge |
| curseurs et `stock-preview-v1-*` | État technique, jamais une capitalisation |

## Documentation et contexte

`AGENTS.md` route vers ce runbook et `backlog/index.md`. Les connaissances durables sont dans `backlog/capitalizations/<domaine>.md`, avec statut, décision, preuves, limites, sources et empreinte. Les reçus datés et anciens runbooks ne sont pas chargés par défaut.

Budgets vérifiés par tests : AGENTS + profil Backlog + index ≤ 12K tokens estimés ; chaque document de domaine ≤ 4K tokens et index ≤ 2K tokens. Une synthèse de ticket reste ≤ 2 400 caractères. Le schedule du lundi 03:37 UTC agrège au plus 20 tickets sur une fenêtre de 35 jours, avec dispatch manuel par numéros pour le rattrapage. La mise à jour est idempotente par marqueur `backlog-capitalization-synthesis-v1`, met à jour l'index et ouvre une PR brouillon ; tout dépassement de budget arrête la PR sans tronquer le document.

## Retrait de l'ancien dispositif

Après le double pilote et une période de parité, retirer dans une PR distincte le contrôleur externe, les modes FLUX/STOCK/nightly redondants et leurs curseurs. Ne pas supprimer les anciennes refs protégées ni réécrire les reçus historiques dans le même changement. Tant que ce retrait n'est pas fusionné, les switches anciens restent une garde opposable.
