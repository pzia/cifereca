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

## Du choix à la mise en file

Dans la Bibliothèque ou les Liseuses, le parcours unitaire concerne un nouveau souhait EPUB. Le réglage de la liseuse vaut « Sans proposition » par défaut. Un profil désactivé reste mémorisé. Le transformer EPUB demande aussi une activation explicite de `offer_reader_optimization`. Son seuil strict `reader_threshold_mib` vaut 8 Mio par défaut, réglable de 1 à 15. Il ne modifie pas le plafond du lecteur. Sans contribution applicable, le parcours ordinaire reste disponible.

La boîte de dialogue propose l’annulation par défaut, le fichier original et les options vérifiées. `submit_variant` consomme la revue une seule fois. La tâche de transformation ou de réutilisation passe par les brokers existants. Le Core contrôle l’origine, le placement, le profil, le transformer, sa version, la recette sans options, les octets et le gain de taille. Le cache reste distinct du souhait. Une transformation réussie peut donc laisser une variante sans souhait si la cible change.

Avec `queue=True`, la transaction du souhait revalide les métadonnées et la révision du profil, la liaison active, l’absence de choix concurrent et la variante exacte. Après les lectures SQL, le Core reprend sans attente les verrous du cycle de vie, de la source, du rattachement et de l’identité. Il compare les révisions à celles de la revue et les garde jusqu’à la fin de la transaction. Un verrou occupé ou une révocation entraîne un refus, y compris si l’identité ou le service a retrouvé sa valeur initiale. Aucun appel de plugin sous ces verrous.

Le souhait est alors « keep » et son état observé reste inconnu. La copie physique nécessite toujours sa propre confirmation et ses contrôles USB. Aucun retour silencieux à l’original après admission. Une revue ne survit pas à la fermeture. Une nouvelle revue peut proposer la variante vérifiée sans réécrire ses octets.

## Vérification et limites

- `tests/test_reader_transfer_preparation.py` exerce le registre et les ZIP. `tests/test_usb_contract_delivery.py` couvre aussi la copie sans Optimizer.
- Avec les dépendances du transformer et GTK sous Xvfb, exécuter `python -m pytest tests/reader_transfer_witness.py tests/test_reader_preparation_gtk.py`. Le témoin utilise une liseuse locale de test, vérifie la reprise après réouverture et distingue confirmation graphique et copie physique.
- Pas de dialogue groupé, de reprise automatique, de notification post-commit ni de point d’extension tiers dans ce parcours.
