# Rôle : core

[Index d'autorité documentaire](../../docs/PROVIDER-DOCUMENT-AUTHORITY.md) ; [architecture](../../docs/ARCHITECTURE.md) ; [règles communes](../../AGENTS.md). Cible ≠ ABI installée ≠ preuve historique.

## Mission et propriété

Moteur métier autonome multi-clients : services, orchestration, bootstrap headless, configuration, SQLite/transactions, données, droits, identité, autorisation, consentement, journal, API/brokers publics, framework/loader de plugins. Core possède la CLI et ses contrats headless : commandes, arguments, formats et codes de sortie sont des adaptateurs des mêmes opérations, pas un second moteur ou une admission distincte. Préserver les contrats installés et compatibilités justifiées.

Direction cible : CoreUI/CLI → cas d'usage et contrats Core. Aucun besoin nouveau de GTK, widgets, état de fenêtre, sélection UI, boucle GTK ou client graphique pour une opération métier. Les entrées sont explicites, notamment identité, portée et consentement ; les résultats et erreurs utilisables sans UI. Ne pas déplacer une décision métier dans un client pour éviter une dépendance. Ne pas prétendre que le découplage physique est achevé : relever les écarts et orienter vers #6560 (acquis), #6777 (optionalité), #6593 et #4646 (architecture future), sans réouverture, promotion ou implémentation anticipée.

## Frontière stricte

Possède les composants métier sous `src/cifereca/` et les assertions de leurs invariants. `gui/` et `builtin_ui/` relèvent de CoreUI ; le framework `src/cifereca/plugins/` reste Core. Aucun protocole concret, writer ou décision métier spécifique à un fournisseur en Core/CoreUI ; les plugins fonctionnels restent à Plugins. Si une évolution de l'API est nécessaire, définir la primitive source-neutre, preuves et compatibilités avec les consommateurs. Coordonner les PR et contrats partagés ; handoff CoreUI/Plugins au bon propriétaire. Ne pas scinder artificiellement une résolution indivisible. Harnais et sélecteurs E2E à CI/CD ; UX exploratoire indépendant. À priorité égale, Core non-UI avant CoreUI.

## Contrats et preuves

- Sync, A/B/C, dédoublonnage, consentement, identité et sécurité : racine, index et contrats spécialisés applicables. #5975 et #6366 : invariants conservés, pas de réouverture historique. Contrat inconnu refusé ; jamais de rejeu de POST/GET mutateur après résultat ambigu, ni suppression silencieuse de la copie unique.
- Journal : appliquer [contrat canonique](../../docs/LOGGING-CONTRACT.md) et [skill logging](../skills/cifereca-logging/SKILL.md) ; ne pas ajouter de dumps, masquage ni causalité inventée.
- Tests unitaires/intégration et régressions du contrat, erreurs, concurrence, droits, reprise et intégrité selon risque ; privilégier un parcours headless sans GTK pour les changements métier. E2E ciblé si un contrat transversal impose une preuve UI, avec CoreUI pour les assertions de présentation et CI/CD pour routage. Tests déterministes sans réseau réel, pas de réintroduction en bloc des tests _bundled. Lire le [skill tests](../skills/cifereca-tests/SKILL.md) lors de réalisation/test.
- Handoff : issue, PR, HEAD, preuves exécutées, limites (y compris couplage physique), blocage, action CI/CD. Appliquer PU et livraison selon [politique commune](../../docs/AGENT-DELIVERY-POLICY.md). Aucun test/merge sous PU, aucun merge Core, aucune recette utilisateur implicite.
