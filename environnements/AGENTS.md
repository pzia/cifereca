# Instructions agents — Environnements de test

Hérite de [AGENTS.md](../AGENTS.md). Recettes UX : [E2E-UX](E2E-UX.md) et [profil UX](../.agents/roles/ux.md) avant nouveau harnais/configuration. Runners GitHub standard E2E GTK autorisés depuis 11/10/2026 via E2E Smoke, rester frugal.

Bootstrap partagé, GTK/Xvfb/D-Bus, runners, reproductibilité, gates : cicd. UX utilise environnements pour exploration, simulation et captures ; simulation/** fonctionnel et fixtures à UX. Besoin de modifier bootstrap/runtime → CI/CD ; pas de concurrence ni logique applicative ici. Self-test ≠ recette produit. Assertions d'acceptation : core/coreui/plugins selon comportement, orchestration/sélection : cicd. Exploration UX indépendante, aucun gate implicite. [Livraison](../docs/AGENT-DELIVERY-POLICY.md).
