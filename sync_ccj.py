#!/usr/bin/env python3
"""
Synchronise la watchlist du CCJ (base Notion « Livres et films ») dans UN SEUL
message Discord, envoyé par un webhook et modifié à chaque changement.

Variables d'environnement (secrets GitHub) :
  NOTION_TOKEN          clé de l'intégration Notion (commence par ntn_ ou secret_)
  DISCORD_WEBHOOK_URL   URL du webhook Discord du salon
  DISCORD_MESSAGE_ID    identifiant du message à modifier (vide au tout premier lancement)
Optionnel :
  NOTION_DATA_SOURCE_ID identifiant de la base (déjà rempli par défaut)

Lancement local pour vérifier la liste sans toucher à Discord :
  NOTION_TOKEN=... python3 sync_ccj.py --apercu

Aucune dépendance : uniquement la bibliothèque standard de Python 3.8+.
"""

import json
import os
import sys
import urllib.error
import urllib.request
from datetime import datetime, timezone

# --- Réglages -----------------------------------------------------------------

DATA_SOURCE_ID = os.environ.get(
    "NOTION_DATA_SOURCE_ID", "2bed7fd3-b5ef-80b2-b94a-000b4605a63d"
).strip()
NOTION_VERSION = "2025-09-03"

# Noms des champs dans la base Notion (à changer ici si tu les renommes)
CHAMP_TITRE = "Nom"
CHAMP_CATEGORIE = "Recommandé par"   # multi-sélection, on garde « CCJ »
CHAMP_QUI = "Qui (CCJ) ?"            # texte : prénom de la personne
CHAMP_ETAT = "État"                  # statut, on garde « À voir »
CHAMP_ANNEE = "Année de sortie"      # nombre
CHAMP_REAL = "Auteur"                # texte : réalisateur·ice

VALEUR_CATEGORIE = "CCJ"
VALEUR_ETAT = "À voir"

TITRE_MESSAGE = "🎬 Watchlist du CCJ"
COULEUR = 0xE67E22                   # orange
SANS_NOM = "Sans prénom"
LIMITE_DESCRIPTION = 4096            # limite Discord pour le texte d'un embed

USER_AGENT = "DiscordBot (https://github.com, 1.0) ccj-watchlist-sync"


# --- Outils HTTP --------------------------------------------------------------

def appel(methode, url, etiquette, entetes=None, corps=None):
    """Appel HTTP JSON. `etiquette` sert aux messages d'erreur (jamais l'URL,
    qui contient le jeton du webhook)."""
    donnees = json.dumps(corps).encode("utf-8") if corps is not None else None
    h = {"Content-Type": "application/json", "User-Agent": USER_AGENT}
    h.update(entetes or {})
    req = urllib.request.Request(url, data=donnees, method=methode, headers=h)
    try:
        with urllib.request.urlopen(req, timeout=30) as rep:
            brut = rep.read()
            return json.loads(brut) if brut else None
    except urllib.error.HTTPError as err:
        detail = err.read().decode("utf-8", errors="replace")[:500]
        raise ErreurAppel(err.code, etiquette, detail) from None
    except urllib.error.URLError as err:
        raise ErreurAppel(0, etiquette, str(err.reason)) from None


class ErreurAppel(Exception):
    def __init__(self, code, etiquette, detail):
        super().__init__(f"{etiquette} : erreur {code} – {detail}")
        self.code = code
        self.etiquette = etiquette
        self.detail = detail


def arret(message):
    print(f"❌ {message}", file=sys.stderr)
    sys.exit(1)


# --- Lecture de Notion --------------------------------------------------------

def lire_texte(prop):
    if not prop:
        return ""
    type_ = prop.get("type")
    if type_ in ("title", "rich_text"):
        return "".join(t.get("plain_text", "") for t in prop.get(type_, [])).strip()
    return ""


def lire_nombre(prop):
    if prop and prop.get("type") == "number":
        return prop.get("number")
    return None


def recuperer_films(jeton):
    url = f"https://api.notion.com/v1/data_sources/{DATA_SOURCE_ID}/query"
    entetes = {"Authorization": f"Bearer {jeton}", "Notion-Version": NOTION_VERSION}
    filtre = {
        "and": [
            {"property": CHAMP_CATEGORIE, "multi_select": {"contains": VALEUR_CATEGORIE}},
            {"property": CHAMP_ETAT, "status": {"equals": VALEUR_ETAT}},
        ]
    }
    films, curseur = [], None
    while True:
        corps = {"filter": filtre, "page_size": 100}
        if curseur:
            corps["start_cursor"] = curseur
        try:
            rep = appel("POST", url, "Lecture de la base Notion", entetes, corps)
        except ErreurAppel as e:
            if e.code == 401:
                arret("Notion refuse la clé : vérifie le secret NOTION_TOKEN.")
            if e.code == 404:
                arret("Notion ne trouve pas la base : connecte ton intégration à la base "
                      "« Livres et films » (••• → Connexions).")
            arret(str(e))
        for page in rep.get("results", []):
            p = page.get("properties", {})
            titre = lire_texte(p.get(CHAMP_TITRE))
            if not titre:
                continue
            annee = lire_nombre(p.get(CHAMP_ANNEE))
            films.append({
                "titre": titre,
                "qui": lire_texte(p.get(CHAMP_QUI)),
                "annee": int(annee) if annee else None,
                "real": lire_texte(p.get(CHAMP_REAL)),
            })
        if not rep.get("has_more"):
            break
        curseur = rep.get("next_cursor")
    return films


# --- Mise en forme du message -------------------------------------------------

def echapper(texte):
    """Neutralise la mise en forme Discord dans les titres et les noms."""
    for c in ("\\", "*", "_", "~", "`", "|"):
        texte = texte.replace(c, "\\" + c)
    return texte


def cle_tri(texte):
    return texte.casefold()


def construire_description(films):
    if not films:
        return "Aucun film à voir pour l'instant 🍿"

    # Regroupe par personne. On garde la première écriture rencontrée d'un
    # prénom, mais « nico » et « Nico » sont comptés comme la même personne.
    groupes, noms = {}, {}
    for f in films:
        brut = f["qui"] or SANS_NOM
        cle = brut.casefold()
        noms.setdefault(cle, brut[:1].upper() + brut[1:])
        groupes.setdefault(cle, []).append(f)

    blocs = []
    ordre = sorted(groupes, key=lambda c: (c == SANS_NOM.casefold(), c))
    for cle in ordre:
        liste = sorted(groupes[cle], key=lambda f: cle_tri(f["titre"]))
        lignes = [f"**👤 {echapper(noms[cle])}** · {len(liste)}"]
        for f in liste:
            ligne = f"• {echapper(f['titre'])}"
            if f["annee"]:
                ligne += f" ({f['annee']})"
            if f["real"]:
                ligne += f" — *{echapper(f['real'])}*"
            lignes.append(ligne)
        blocs.append("\n".join(lignes))

    texte = "\n\n".join(blocs)
    if len(texte) > LIMITE_DESCRIPTION:
        coupe = texte[: LIMITE_DESCRIPTION - 40].rsplit("\n", 1)[0]
        texte = coupe + "\n\n*… liste coupée (trop longue pour Discord)*"
    return texte


def construire_embed(films):
    total = len(films)
    pied = f"{total} film{'s' if total > 1 else ''} à voir · mis à jour depuis Notion"
    return {
        "title": TITRE_MESSAGE,
        "description": construire_description(films),
        "color": COULEUR,
        "footer": {"text": pied},
        "timestamp": datetime.now(timezone.utc).isoformat(timespec="seconds"),
    }


def meme_contenu(ancien_message, embed):
    """Compare titre, texte et pied (pas l'heure) pour éviter les modifs inutiles."""
    anciens = (ancien_message or {}).get("embeds") or []
    if not anciens:
        return False
    a = anciens[0]
    return (
        a.get("title") == embed["title"]
        and (a.get("description") or "").strip() == embed["description"].strip()
        and (a.get("footer") or {}).get("text") == embed["footer"]["text"]
    )


# --- Discord ------------------------------------------------------------------

def publier(webhook, message_id, embed):
    corps = {"content": "", "embeds": [embed], "allowed_mentions": {"parse": []}}

    if not message_id:
        if os.environ.get("GITHUB_EVENT_NAME") == "schedule":
            arret("DISCORD_MESSAGE_ID est vide. Lance d'abord le workflow à la main "
                  "(onglet Actions → Run workflow), puis ajoute l'identifiant affiché "
                  "comme secret DISCORD_MESSAGE_ID.")
        rep = appel("POST", webhook + "?wait=true", "Envoi du message Discord", corps=corps)
        nouvel_id = rep.get("id")
        print("✅ Message créé dans Discord.")
        print("")
        print("👉 Copie cet identifiant et ajoute-le comme secret DISCORD_MESSAGE_ID :")
        print(f"   {nouvel_id}")
        print("")
        print("Sans ce secret, chaque lancement manuel créerait un nouveau message.")
        return

    url_message = f"{webhook}/messages/{message_id}"
    try:
        actuel = appel("GET", url_message, "Lecture du message Discord")
    except ErreurAppel as e:
        if e.code == 404:
            arret("Discord ne trouve pas le message (supprimé, ou envoyé par un autre "
                  "webhook). Vide le secret DISCORD_MESSAGE_ID et relance à la main "
                  "pour en créer un nouveau.")
        if e.code == 401:
            arret("Discord refuse le webhook : vérifie le secret DISCORD_WEBHOOK_URL.")
        arret(str(e))

    if meme_contenu(actuel, embed):
        print("ℹ️  Rien n'a changé dans la watchlist, message laissé tel quel.")
        return

    try:
        appel("PATCH", url_message, "Modification du message Discord", corps=corps)
    except ErreurAppel as e:
        arret(str(e))
    print("✅ Message Discord mis à jour.")


# --- Point d'entrée -----------------------------------------------------------

def main():
    apercu = "--apercu" in sys.argv

    jeton = os.environ.get("NOTION_TOKEN", "").strip()
    if not jeton:
        arret("Le secret NOTION_TOKEN est vide.")

    films = recuperer_films(jeton)
    embed = construire_embed(films)
    print(f"📋 {len(films)} film(s) CCJ « {VALEUR_ETAT} » trouvés dans Notion.")

    if apercu:
        print("")
        print(embed["title"])
        print("")
        print(embed["description"])
        print("")
        print(embed["footer"]["text"])
        return

    webhook = os.environ.get("DISCORD_WEBHOOK_URL", "").strip().split("?")[0].rstrip("/")
    if not webhook.startswith("https://"):
        arret("Le secret DISCORD_WEBHOOK_URL est vide ou invalide.")
    message_id = os.environ.get("DISCORD_MESSAGE_ID", "").strip()

    try:
        publier(webhook, message_id, embed)
    except ErreurAppel as e:
        arret(str(e))


if __name__ == "__main__":
    main()
