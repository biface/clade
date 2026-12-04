# Contribuer à Clade

Merci de votre intérêt pour le projet. Ce document explique comment configurer
l'environnement de développement et soumettre des modifications.

---

## Prérequis

- Python 3.10 ou supérieur
- [uv](https://github.com/astral-sh/uv), qui gère l'environnement local et
  lance [tox](https://tox.wiki/) avec [tox-uv](https://github.com/tox-dev/tox-uv)
  par `uvx` : ni l'un ni l'autre n'est à installer
- PyCharm est l'IDE recommandé, mais tout éditeur convient

Pour les tests d'intégration uniquement :

- Une instance PostgreSQL (≥ 14) avec l'extension `ltree` activée
- Une base de données et un utilisateur dédiés (voir [Tests d'intégration](#tests-dintégration) ci-dessous)

---

## Mise en place de l'environnement

```bash
git clone git@gitlab.com:open-works/clade.git
cd clade
uv sync              # ou uv sync -p 3.14 pour choisir l'interpréteur
```

`uv sync` crée `.venv` avec le projet et ses seules dépendances d'exécution.
`[tool.uv] constraint-dependencies` dans `pyproject.toml` y maintient Django
sur la version testée (5.2 LTS) ; la contrainte ne s'applique qu'à la
résolution de uv, jamais au paquet publié. `uv.lock` reste local (ignoré par
git). L'outillage — linters, vérification des types, tests, couverture,
documentation — passe par tox, jamais par `.venv`.

---

## Lancer les vérifications en local

Toutes les vérifications qualité sont orchestrées par tox, lancé par `uvx`
pour que tox et tox-uv soient aussi récents qu'en CI :

```bash
uvx --with tox-uv tox -e pre-push
```

`--with tox-uv` permet à tox d'utiliser uv dès le départ au lieu
d'installer tox-uv lui-même. Dans la suite de ce document, `tox` désigne
`uvx --with tox-uv tox`. Les configurations PyCharm de `.run/` l'appellent
de la même façon.

```bash
tox -e pre-push     # chaîne complète : format + qualité + tests + couverture
tox -e flake8       # flake8 — lint
tox -e black-check  # black — vérification du format
tox -e isort-check  # isort — vérification de l'ordre des imports
tox -e basedpyright # basedpyright — vérification des types
tox -e bandit       # bandit — analyse de sécurité
tox -e py312        # pytest — une version Python : py310 à py314, un job CI chacune
tox -e coverage     # pytest + rapport de couverture (install éditable)
```

Tous les environnements doivent passer avant d'ouvrir une merge request.

### Le marqueur `scale`

Les cas de comptage de requêtes à N = 1 000 (`tests/test_query_counts.py`) et
les cas de grands lots de `tests/test_batching.py` portent le marqueur
`scale`. Leur résultat ne dépend pas de la version de Python et ils durent
plusieurs secondes : ils s'exécutent une fois par pipeline, dans `py312` et
`coverage` ; `py310`, `py311`, `py313` et `py314` les désélectionnent. Pour
les lancer en local : `tox -e py312`, ou seuls avec
`pytest -m "scale and not integration"`.

Marquer un nouveau test `scale` lorsque son résultat ne dépend pas de la
version de Python et qu'il dure plus de quelques secondes.

### Tests de comptage de requêtes

`tests/test_query_counts.py` fixe chaque chemin d'écriture et de lecture de
clade à un nombre exact d'instructions SQL, et prouve qu'une opération qui
ne doit pas croître avec N envoie le même nombre à N = 10 et N = 1 000.

- Les comptes sont exacts. Une modification qui en change un le met à jour
  dans la même merge request, avec sa raison dans le commentaire qui le
  consigne.
- Quand une optimisation change un compte, garder le test existant et son
  scénario, ajuster le compte, puis ajouter les nouveaux cas.
- Un terme qui dépend du backend — le nombre de lignes qu'une écriture en
  masse envoie par instruction, la façon dont le `CASCADE` de Django met une
  clé étrangère à NULL sur MariaDB — est calculé à partir du backend
  (`clade._batching`, `connection.features`, `connection.ops`), jamais évité
  en gardant N petit.

---

## Tests d'intégration

Les tests d'intégration s'exécutent contre une instance PostgreSQL réelle avec
l'extension `ltree`. Ils ne tournent qu'en local jusqu'à la v1.0.0 (DD-011).

### Configuration PostgreSQL

Se connecter en tant que superutilisateur PostgreSQL et exécuter :

```sql
CREATE USER clade_dev WITH PASSWORD 'votre_mot_de_passe';
CREATE DATABASE clade_test OWNER clade_dev;
\c clade_test
CREATE EXTENSION IF NOT EXISTS ltree;
GRANT ALL PRIVILEGES ON DATABASE clade_test TO clade_dev;
```

Django crée la base de test en clonant `template1`. L'extension `ltree` doit
donc être activée sur `template1` également :

```sql
\c template1
CREATE EXTENSION IF NOT EXISTS ltree;
```

Cette étape requiert les droits superutilisateur et n'est à effectuer qu'une
seule fois par installation PostgreSQL.

Ajouter les lignes suivantes dans `pg_hba.conf` :

```
local  clade_test  clade_dev              password
host   clade_test  clade_dev  127.0.0.1/32  scram-sha-256
```

Recharger ensuite PostgreSQL :

```bash
sudo systemctl reload postgresql
```

### Fichier de configuration local

Créer le fichier `tests/settings_integration_local.py` avec le contenu suivant,
puis remplacer `"votre_mot_de_passe"` par votre mot de passe local :

```python
# =============================================================================
# tests/settings_integration_local.py — Credentials locaux pour les tests d'intégration.
#
# CE FICHIER EST DANS .gitignore — ne jamais le commiter.
# =============================================================================

from tests.settings_integration import *  # noqa: F401, F403

DATABASES["default"]["PASSWORD"] = "votre_mot_de_passe"  # noqa: F405
```

Ce fichier est dans `.gitignore` — ne jamais le commiter.

### Lancer les tests d'intégration

**Local** — utilise `settings_integration_local.py` (credentials dans le fichier) :

```bash
tox -e integration
```

**CI** — utilise `settings_integration.py` (mot de passe via la variable `CLADE_DB_PASSWORD`) :

```bash
CLADE_DB_PASSWORD=votre_mot_de_passe tox -e integration-ci
```

L'environnement `integration-ci` est utilisé par le pipeline schedulé GitLab
à partir de la v1.0.0 (DD-011), avec `CLADE_DB_PASSWORD` déclarée comme variable
masquée dans les paramètres du dépôt.

---

## Benchmarks

La suite de benchmarks (`tests/benchmarks/`, marqueur `benchmark`) mesure la
croissance des opérations de clade avec le nombre de nœuds : écritures et
lectures de parenté sur trois formes d'arbre (chaîne, plat, équilibré), et
sauvegardes et suppressions Affinity sur un groupe direct et sur une
composante de fermeture `shared=True`. Elle s'exécute sur la base PostgreSQL
des tests d'intégration, avec de vrais modèles et de vrais signaux, et ne
produit que des mesures : aucun résultat lent ne fait échouer quoi que ce soit.

Tous les autres environnements la désélectionnent : `tox -e pre-push` ne la
lance jamais.

```bash
tox -e benchmark                          # exécution complète
tox -e benchmark -- -k "flat-1000-"       # une forme et une taille
CLADE_BENCH_BUDGET=1 tox -e benchmark     # moins de rounds, exécution rapide
```

- **Prérequis** : la configuration PostgreSQL et le fichier
  `settings_integration_local.py` décrits dans
  [Tests d'intégration](#tests-dintégration), et `pytest-benchmark` (installé
  par l'environnement tox).
- **Rapport** : `.benchmarks/benchmark.json` (ignoré par git), au format JSON
  de pytest-benchmark. Chaque mesure porte un `extra_info` (`op`, `shape`, `n`,
  `rows`, `queries`) et le rapport consigne le moteur de base de données sous
  `machine_info.clade` ; le nom de la machine en est retiré.
- **Rounds** : une exécution non chronométrée chauffe les caches et compte les
  requêtes, puis autant de rounds que le permet un budget de
  `CLADE_BENCH_BUDGET` secondes (10 par défaut), entre 1 et 10. Chaque round
  s'exécute dans un savepoint annulé ensuite : tous partent du même arbre.
- **Tailles** : N = 100 à 100 000 par pas de √10, soit trois décades. Une
  chaîne est aussi profonde que longue, sa profondeur est donc plafonnée par
  le champ de chemin : clade refuse un chemin plus long que `max_length`, et
  avec le champ par défaut les points les plus profonds de la grille de la
  chaîne sont signalés comme ignorés. La chaîne ne couvre donc jamais les
  deux décades qu'exige une classe de croissance. Les composantes de
  fermeture s'arrêtent à n = 1 000 : elles contiennent n(n−1)/2 lignes.
- **Ordre et compaction** : chaque module compacte ses tables une fois
  construites, hors de la transaction de test (`VACUUM FULL ANALYZE` sur
  PostgreSQL, statistiques seules ailleurs), puis mesure les lectures avant
  les écritures, chaque variante GiST juste après son opération, et en
  dernier les écritures qui réécrivent toute la table. Chaque round d'une
  écriture est annulé, et sur PostgreSQL une écriture annulée laisse des
  versions mortes de lignes : des lectures mesurées après de telles
  écritures parcourraient plus de pages que la table n'en contient. Garder
  cet ordre en ajoutant une opération (`tests/test_bench_order.py` le
  vérifie).
- **Exécutions de référence** : l'exécution de base, avant les optimisations
  d'un jalon, et l'exécution finale, après, sont faites sur la même machine et
  versionnées sous `docs/source/performance/data/`. Le guide de performance
  (`docs/source/concepts/performance.md`) les présente, avec les tableaux qui
  en sont générés sous `docs/source/performance/`.

Pour analyser un rapport — exposant, modèles ajustés et classe de croissance
par opération, forme et moteur, en tableau Markdown, avec en option une figure
SVG par opération — utiliser le script de courbes de croissance. Il ne
demande que la bibliothèque standard ; les figures demandent matplotlib, que
`tox -e growth` installe dans son propre environnement :

```bash
python .tox-config/scripts/growth.py .benchmarks/benchmark.json
tox -e growth -- .benchmarks/benchmark.json --plots figures/
tox -e growth -- --compare BASE.json FINALE.json --output comparaison.md
```

Une classe demande au moins deux décades de N : les séries plus courtes (la
chaîne) sont signalées en *plage insuffisante* (*insufficient range*).
Constante et logarithmique se décident sur la croissance sur toute la plage ;
linéaire et polynomiale sur l'exposant de l'approximation a + b·N^k, qui met
le coût fixe à part.

En CI, le job `benchmark:mariadb` exécute la même suite sur MariaDB
(`tox -e benchmark-mariadb-ci`) sur les tags de version et sur les pipelines
planifiés dont la planification définit `CLADE_BENCHMARK=1`. Il ne bloque
jamais un pipeline et conserve le rapport JSON comme artefact.

---

## Nommage des branches

Suivre la stratégie de branches du projet :

```
feature/description-courte  →  update/x.y.z  →  staging  →  main
```

Exemples de noms de branches :
- `feature/lookups-ltree`
- `feature/cas-limite-fratrie`
- `feature/guide-contribution`

---

## Messages de commit

Suivre le format [Conventional Commits](https://www.conventionalcommits.org/fr/) :

```
type(scope): description courte

Corps optionnel expliquant le pourquoi, pas le quoi.

Refs: #42
```

Types : `feat`, `fix`, `docs`, `chore`, `ci`, `test`, `refactor`, `perf`, `style`.

---

## Ouvrir une merge request

1. Créer une branche `feature/*` depuis `update/x.y.z`
2. Apporter vos modifications — garder un périmètre ciblé
3. Vérifier que `tox -e pre-push` passe
4. Ouvrir une merge request ciblant `update/x.y.z` sur GitLab avec :
   - Un titre clair suivant la convention de commit
   - Une description expliquant la motivation et l'approche
   - Une référence à l'issue concernée (`Closes #xx`)

---

## Décisions de conception

Les choix architecturaux significatifs sont documentés dans les
[issues DD sur GitLab](https://gitlab.com/open-works/clade/-/issues?label_name=type%3A+decision)
sous forme de fiches numérotées `DD-xxx`.
Si votre contribution implique un choix architectural, ouvrez d'abord une issue
`type: decision` et référencez-la dans votre merge request.

---

## Code de conduite

Tous les contributeurs sont tenus de respecter le
[Code de Conduite](CODE_DE_CONDUITE.md).
