# ADR #6777 · Préparer un transfert vers une liseuse

## Décision proposée pour #6775

Le Core possède le point facultatif `reader.transfer.prepare.v1`, introduit dans Plugin API 1.4.10. Une contribution est un port du service existant `document.transformer`, sous contrat `cifereca.document.transformer/1`. Le gestionnaire reste seul responsable du chargement, de l’activation et de la révocation. Les services existants sans cette capacité restent inchangés.

Le choix appartient à l’utilisateur. Un résultat n’autorise ni transformation, ni inscription d’intention, ni transfert. Le réglage est désactivé par défaut. Le Core reçoit un choix explicite de profil pour la cible. Aucun profil global de substitution n’est consulté. Le plugin voit le format, la taille vérifiée, le profil de destination et l’échéance monotone. Il ne reçoit aucun chemin, identifiant d’usager, secret, connexion SQL, droit ou bail d’écriture par ce port. Les plugins installés restent du code de confiance dans le processus.

## Audit des primitives

- Le manifeste, les dépendances, le registre `services`, la configuration et le cycle de vie distinguent déclaration, disponibilité et aptitude. L’instance publique reste un singleton. Les faits et le contrôle de validité sont propres à l’opération.
- Le stockage fournit `device_usb_send_choice`. Un choix de variante existant ou une intention antérieure interdit de recalculer une proposition pour l’original. Le Core vérifie la déclaration de formats, le placement exact, le SHA et les octets via les contrôles USB en lecture seule. La limite existante de 16 Mio reste applicable à ce parcours. Un seuil de 20 Mio ne pourrait donc pas déclencher cette préparation.
- `ArtifactExecutionBrokerImpl.admit_transform` exige une identité et un placement précis. Son plan et son exécution nécessitent des baux inadaptés à la simple suggestion. Le broker de routage générique exclut explicitement les cibles USB. La préparation n’appelle aucun de ces exécuteurs.
- Les points d’intégration de mise en file sont `gui/library_usb_intents.py` et `gui/reader_intent_actions.py`. Le contrôle du choix dans la transaction de stockage, les tâches, la publication des variantes et l’exécuteur USB restent nécessaires après le consentement.

## Exemple de manifeste

Extrait de contribution, à intégrer dans un package de manifeste 1 demandant `plugin_api` dans l’intervalle `>=1.4.10,<2`.

```json
{
  "id": "example.epub",
  "type": "document.transformer",
  "version": "1.0.0",
  "entrypoint": "example_epub:PLUGIN",
  "display_name": "EPUB",
  "instantiation": "singleton_public",
  "enabled_by_default": false,
  "priority": 50,
  "capabilities": ["artifact.plan", "artifact.transform", "reader.transfer.prepare.v1"],
  "requires_contracts": [
    {"category": "device.profile", "contract": "cifereca.device.profile", "version": ">=1,<2",
     "mode": "required", "capabilities": ["device.profile.describe"]}
  ]
}
```

Le transformer conserve ses méthodes habituelles. Exemple de méthode facultative avec un seuil configuré en octets.

```python
from cifereca.plugin_api import TransferFacts, TransferProposal

def prepare_transfer(self, facts: TransferFacts) -> TransferProposal | None:
    if facts.media_format == "epub" and facts.size_bytes > self.threshold_bytes:
        return TransferProposal("epub.optimize")
    return None
```

## Découverte et exécution préparatoire

1. Une action explicite déclenche la préparation hors du fil GTK. Le Core vérifie l’opt-in et le service de profil actif. La découverte seule n’appelle jamais le port.
2. Le registre fournit les contributions prêtes. Chaque prérequis participant précède son dépendant. Entre candidats disponibles, la priorité décroissante puis l’identifiant croissant déterminent l’ordre.
3. Le Core capture les faits et libère le verrou de lecture avant tout appel. La proposition désigne une capacité du seul contributeur. Les erreurs sont ramenées à des codes stables.
4. Le Core revalide l’état au retour puis au choix explicite. L’option choisie reste liée à la revue. Une copie de sa valeur ou une option provenant d’une autre revue ne convient pas.

| Situation | Résultat |
|---|---|
| OFF, zéro contribution ou abstention | Aucune proposition. Le transfert ordinaire conserve ses règles. |
| Profil absent | Indisponibilité locale. Aucun choix implicite de profil. |
| Plusieurs propositions | Conflit explicite, aucune composition automatique. |
| Cycle | Blocage par le gestionnaire ou refus du cycle résiduel. |
| Erreur ou résultat mal formé | Contribution en échec, dépendants ignorés, indépendants encore consultables. |
| Annulation, délai, récursion | Abandon ou refus local. Échéance coopérative vérifiée avant et après chaque appel, sans interruption forcée du code tiers. |
| Changement d’identité, service, priorité, configuration, cible ou source | Refus de la revue périmée. Réexaminer avant tout consentement. |

## Limites de cette tranche

Ce port ne publie aucune tâche. La réutilisation d’une variante compatible, la vérification de la capacité déclarée lors de l’admission, l’opt-in par cible, le dialogue groupé, le traitement des reprises et l’exécution réelle relèvent de l’intégration. Ni la découverte, ni un verdict structurel ne prouvent un droit de copie. Aucun retour silencieux à l’original après l’admission d’une variante. Les notifications post-commit, les étapes mutantes génériques et les points d’extension de tiers restent hors de cette tranche.
