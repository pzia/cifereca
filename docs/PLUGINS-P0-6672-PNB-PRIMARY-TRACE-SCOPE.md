# #6672 / #8642 — lot scope primaire et trace de lecture

Staging depuis 355298dbb63d55218409ea45004d256154cfc5fa.
La PR #8643 reste sur fd8d0ae5dc5a (6/6 PASS). Aucun merge, PU ou release.

Le scope privé accepte désormais l'identifiant de compte vide comme valeur
exacte, à condition que fournisseur/instance/identité soient présents.
Le broker Diagnostics vérifie la connexion et l'unique compte Account
primaire vide et le descripteur installé attestant la convention existante
LoanInventoryScope ; le scope manuel tout-vide reste distinct. Aucune
substitution de "primary" : le parseur compare la valeur amont exacte,
y compris le compte secondaire littéral "primary". Le worker accepte la
chaîne vide ; l'admission de rejeu exige le descripteur pour ce cas.
Les projections inventaire/recette/sélection utilisent cette même portée.
Aucune extension d'autorité d'acquisition ou de droit.

Le Core arme une portée de lecture sur le task_ref existant avant la
lecture de prêts. Le provider ouvre une portée enfant AVANT les deux GET
ListLoans, refermée avant enrichissement. Le Core consomme son identifiant
de preuve au retour du snapshot. L'archive conserve le filtre exact
task_ref existant : l'échange est corrélé au moment de sa production,
pas sélectionné par URL a posteriori. Double lecture ou exception dans
la portée => preuve enfant invalide ; pas de repli sur la bande parent.
Le parser exige toujours les deux GET complets dans l'ordre et le même
emprunteur ; aucune requête supplémentaire. Les anciennes archives ne
sont pas réécrites. Pas de second moteur.

Tests versionnés (portée enfant, double lecture, exception, compte exact,
alias littéral, autorisation primaire/doublon/révocation). Le checkout
complet reste indisponible : aucune qualification installée ni terrain
nouvelle déclarée. Les tests de la PR verte restent reçus sur son SHA,
pas sur ce nouveau lot. Le contrat de corrélation transverse et les
tests historiques doivent être reçus avant activation. CI consolidée
avec Brotli après revue. NO-GO API App générique inchangé.
