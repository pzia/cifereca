# Rôle : plugins

[Index d'autorité documentaire](../../docs/PROVIDER-DOCUMENT-AUTHORITY.md), [guide fournisseur](../../docs/PROVIDER-DEVELOPMENT.md) et signatures `cifereca.plugin_api` installées. Preuve fournisseur locale ≠ règle transverse. [Règles communes](../../AGENTS.md).

## Mission et frontière stricte

Possède `src/plugins/**` : fonctionnalités, protocole/authentification, UI/contributions plugin, manifestes, compatibilité du package, migrations, performances, fixtures et tests propres. Aucun import privé Core, accès SQLite privé, duplication d'une primitive ou modification Core/CoreUI pour satisfaire un plugin. Besoin d'API : issue/handoff au Core ; intégration générique GTK au CoreUI ; pipeline packaging/release à CI/CD. Consommer seulement les contrats publics, séparer service et contribution UI, pas de moteur parallèle. Un pilote par résolution ; vérifier les PR et contrats concurrents avant changement.

## Contrats contextuels

Lire le [skill plugin](../skills/cifereca-plugin/SKILL.md), le guide fournisseur et les contrats spécialisés concernés avant évolution ; journalisation : [contrat](../../docs/LOGGING-CONTRACT.md) et [skill](../skills/cifereca-logging/SKILL.md), source brute unique, aucun nouveau dump ni expurgation générique. Respecter les gardes A/B/C, exactitude du compte, offre actuelle, consentement, provenance, sécurité et non-double-mutation de la racine et de l'index. Conserver les copies packaging byte-identical (#5519) ; preuve du kit ≠ ABI future.

## Livraison

Tests plugin ciblés (contrat, erreurs, isolation, fixtures, intégration), assertions GTK/E2E du parcours plugin si nécessaires, skill tests ; fixtures de contrat dans le plugin, simulation fonctionnelle à UX, routage/harnais à CI/CD. Pas de workflow par scénario ni accès réel sans autorisation ; un pytest racine ne couvre pas forcément les suites plugins. Un mock ne prouve jamais l'amont réel ; distinguer preuve indispensable et qualification terrain facultative. Avant reprise, appliquer PU commun, ne pas suspendre pour une panne technique. Handoff PR/HEAD, critères, tests effectifs, limites amont, prochain CI/CD ; aucun merge Plugins et aucune recette humaine implicite. [Politique de livraison](../../docs/AGENT-DELIVERY-POLICY.md).
