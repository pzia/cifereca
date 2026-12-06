# Instructions agents — Tests centraux

Hérite de [/AGENTS.md](../AGENTS.md). Propriétaire de l'invariant : Core métier/headless/CLI = core ; présentation GTK = coreui ; plugin = plugins ; E2E exploratoire/simulation = ux ; découverte, harnais, sélection, lancement, gates et artefacts = cicd. Assertions d'acceptation E2E par propriétaire du comportement ; `e2e/run.py` et orchestration par cicd. Fichiers partagés : vérifier PR et accord du pilote. UX ne corrige pas produit ni gates. [Politique de livraison](../docs/AGENT-DELIVERY-POLICY.md) : preuves proportionnées, pas de recette utilisateur implicite.

## Gouvernance du patrimoine de tests (#8216)

Avant ajout, rechercher témoins du même contrat, enrichir/mutualiser si pertinent. Documenter comportement/régression distincte, pas quota. Préserver négatifs, limites, sécurité, isolation et régressions uniques. Signaux scripts/ci_test_quality.py = candidats, jamais autorisations de suppression ; doublons textuels entre packages peuvent tester sujets différents. Suppression/fusion exige preuve différentielle et revue sémantique du propriétaire.
