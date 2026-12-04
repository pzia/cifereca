# #6672 / #8642 — matrice de rejeu et preuve d'inventaire v1

Référence de départ 950bff25e98b7c0f002755546af409dd1e33df37. Aucun merge.
La passe précédente a enregistré dans ce commit le reçu local déclaré 31/31
du worker et 47 591 comparaisons calendaires, sans qualification installée.
La matrice exécutable versionnée dans tests/test_pnb_confined_replay_matrix.py
étend cette preuve (33 cas), avec les vraies sources et le vrai sous-processus,
sans remplacement du confinement. Les résultats CI du nouveau SHA restent à recevoir.

## Contrat distinct

Le digest historique demeure (id, notice, titre, auteur). Ajout d'un champ
archivé optionnel loan_inventory_digest_v1 (id, notice, titre, support),
calculé sur le même snapshot typé complet, même scope exact, même pagination,
indépendamment des auteurs enrichis. Pas de modification des snapshots,
droits, consentements ou métadonnées en production. Pas de migration fictive
des archives anciennes. Le provider opt-in utilise ce digest seulement s'il
existe, et renvoie inventory_equal / inventory_different, pas equal / different.
Le libellé Diagnostics explicite le périmètre et l'enrichissement non comparé.
Aucun signal de suppression, d'absence de droits ou de fichier.

Paris utilise les deux GET ListLoans exacts (ordre, origine, emprunteur, token/
timestamp). 0/1/N numériques et physiques sont désormais représentables dans
le nouveau digest. Les anciens digests numériques restent unknown. Les bandes
contenant des POST d'enrichissement, des GET supplémentaires, des redirections,
une capture compressée ou incomplète restent non qualifiables ; aucune
sélection partielle ni neutralisation de gardes. La collecte réelle avec cache,
les alias de compte primaire et les archives terrain restent à démontrer.
Aucune extension de l'autorité du Core ou second moteur.

Mutualisation : admission commune de l'enveloppe typée, digest canonique du
worker existant, primitive neutre de livraison déjà partagée. Les deux
transports fournisseur restent distincts en raison de leurs contrats de
sécurité différents. API App reste NO-GO pour activation générique.
Qualification consolidée : PR CI (Core, Paris, BiblioAccess, Diagnostics),
AST, installation complète, E2E, garde ADEPT historique. Aucun PU/release/merge.
