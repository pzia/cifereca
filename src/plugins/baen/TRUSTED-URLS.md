# Baen — provenance des liens publics (0.1.21)

Le plugin Baen accepte seulement les pages et téléchargements liés à
l'origine HTTPS exacte `www.baen.com` (port par défaut ou 443) :

- les URL de fiches provenant des cartes de recherche sont filtrées ;
- les URLs de fiches demandées par `holdings()` et `download_direct()`
  sont revérifiées **avant** tout GET ;
- l'EPUB indiqué dans le HTML d'une fiche n'est transmis au
  transport HTTP sélectionné que si sa destination reste sur la même origine ;
- userinfo, autre schéma/hôte/port, fragments, espaces et contrôles bruts
  ne peuvent définir un destinataire réseau ;
- le client HTTP ne suit plus automatiquement un 30x : un redirect
  renvoie `Baen : public_redirect_unverified` plutôt que d'autoriser
  une requête vers une origine non attestée.

La politique est conservatrice : une URL EPUB CDN externe ou une redirection
légitime devra être **qualifiée** par des preuves réelles et ajoutée
explicitement ; il ne faut pas élargir par un wildcard sans audit.
Les routes de catalogue Baen restent à requalifier sur pages amont actuelles
(cf. PR expérimentale #1057) ; les tests synthétiques ne prouvent ni la
disponibilité du service, ni un téléchargement réel.

Tests hors réseau : `tests/test_trusted_url_p1.py`. Aucun changement au
contrat Core/GTK ni aux droits d'un compte. Suivi #1917.

## Remise publique

Le manifeste exige un service `cifereca.transport` de version 1 avec les
capacités `transport.http`, `transport.streaming` et `transport.atomic`.
Le broker Core `http.public_download` prépare une remise à usage unique
pour le répertoire choisi avant la requête de fiche. La sélection porte
sur l’offre EPUB explicite. Une égalité en tête ou un changement de
génération invalide la remise. Le Core inspecte les octets avant publication.
Une fiche EPUB ne constitue aucune preuve de droit ni d’absence de DRM.
Le fournisseur public reste sans compte. L’indexation par le Core requiert
toujours un propriétaire de connexion attesté.
