from datetime import datetime
from calculations import absences_nj_mois_courant, get_parametre_int


def enregistrer_journal(conn, id_utilisateur, utilisateur_nom, action, cible="", details=""):
    """Enregistre toute action sensible dans la table Journal (audit)."""
    now_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    conn.execute(
        """INSERT INTO Journal (id_utilisateur, utilisateur_nom, action, cible, date_heure, details)
           VALUES (?, ?, ?, ?, ?, ?)""",
        (id_utilisateur, utilisateur_nom or "Système", action, cible, now_str, details),
    )


def _get_preferences_parent(conn, id_parent):
    pref = conn.execute("SELECT * FROM PreferenceParent WHERE id_parent = ?", (id_parent,)).fetchone()
    if pref:
        return dict(pref)
    return {
        "alerte_absence_sms": 1,
        "alerte_absence_email": 1,
        "alerte_rg6_push": 1,
        "publication_bulletin": 1,
    }


def declencher_notifications_appel(conn, id_seance):
    """
    Appelé après validation d'une séance :
    1. Notifie le parent pour chaque étudiant absent ou en retard RG4.
    2. Vérifie le seuil mensuel RG6 (défaut 3 absences NJ) et envoie une alerte critique.
    """
    seance = conn.execute(
        """SELECT s.*, m.libelle_matiere, c.nom_classe
           FROM Seance s
           JOIN Matiere m ON m.id_matiere = s.id_matiere
           JOIN Classe c ON c.id_classe = s.id_classe
           WHERE s.id_seance = ?""",
        (id_seance,),
    ).fetchone()
    if not seance:
        return

    seuil_alerte = get_parametre_int(conn, "seuil_alerte", 3)
    now_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")

    lignes_abs = conn.execute(
        """SELECT p.*, e.nom, e.prenom, e.id_parent
           FROM Presence p
           JOIN Etudiant e ON e.id_etudiant = p.id_etudiant
           WHERE p.id_seance = ?
             AND (p.statut = 'Absent' OR p.compte_absent_rg4 = 1)""",
        (id_seance,),
    ).fetchall()

    for l in lignes_abs:
        if not l["id_parent"]:
            continue

        pref = _get_preferences_parent(conn, l["id_parent"])
        nom_etu = f"{l['prenom']} {l['nom']}"

        # 1. Notification d'absence / retard RG4
        if pref["alerte_absence_sms"] or pref["alerte_absence_email"]:
            if l["statut"] == "Retard":
                titre = f"Retard critique (RG4) — {nom_etu}"
                msg = (
                    f"{nom_etu} est arrivé(e) avec {l['minutes_retard']} min de retard au cours de "
                    f"{seance['libelle_matiere']} ({seance['date_seance']} {seance['heure_debut']}). "
                    f"Comptabilisé comme absence selon le règlement RG4."
                )
            else:
                titre = f"Absence signalée — {nom_etu}"
                msg = (
                    f"{nom_etu} a été marqué(e) absent(e) au cours de {seance['libelle_matiere']} "
                    f"le {seance['date_seance']} ({seance['heure_debut']}-{seance['heure_fin']}). "
                    f"Vous pouvez déposer un justificatif depuis votre espace."
                )
            canal = "SMS + Push" if pref["alerte_absence_sms"] else "Email + Push"
            conn.execute(
                """INSERT INTO Notification (id_parent, id_etudiant, type_notif, titre, message, canal, lu, date_creation)
                   VALUES (?, ?, 'ABSENCE', ?, ?, ?, 0, ?)""",
                (l["id_parent"], l["id_etudiant"], titre, msg, canal, now_str),
            )

        # 2. Alerte critique RG6 si >= seuil mensuel
        nb_nj_mois = absences_nj_mois_courant(conn, l["id_etudiant"])
        if nb_nj_mois >= seuil_alerte and pref["alerte_rg6_push"]:
            titre_rg6 = f"Seuil critique RG6 ({nb_nj_mois} absences) — {nom_etu}"
            msg_rg6 = (
                f"ALERTE USAT : {nom_etu} totalise désormais {nb_nj_mois} absences non justifiées "
                f"ce mois-ci (seuil autorisé : {seuil_alerte}). Veuillez régulariser au secrétariat."
            )
            conn.execute(
                """INSERT INTO Notification (id_parent, id_etudiant, type_notif, titre, message, canal, lu, date_creation)
                   VALUES (?, ?, 'ALERTE_RG6', ?, ?, 'Push Prioritaire', 0, ?)""",
                (l["id_parent"], l["id_etudiant"], titre_rg6, msg_rg6, now_str),
            )


def notifier_decision_justificatif(conn, id_justificatif, decision):
    """Notifie le parent lorsqu'un justificatif est validé (RG5) ou refusé."""
    row = conn.execute(
        """SELECT j.*, p.id_etudiant, e.nom, e.prenom, e.id_parent, s.date_seance, m.libelle_matiere
           FROM Justificatif j
           JOIN Presence p ON p.id_presence = j.id_presence
           JOIN Etudiant e ON e.id_etudiant = p.id_etudiant
           JOIN Seance s ON s.id_seance = p.id_seance
           JOIN Matiere m ON m.id_matiere = s.id_matiere
           WHERE j.id_justificatif = ?""",
        (id_justificatif,),
    ).fetchone()
    if not row or not row["id_parent"]:
        return

    now_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    nom_etu = f"{row['prenom']} {row['nom']}"
    if decision == "Valide":
        titre = f"Justificatif validé (RG5) — {nom_etu}"
        msg = f"Le justificatif du {row['date_seance']} ({row['libelle_matiere']}) a été accepté par le secrétariat."
    else:
        titre = f"Justificatif refusé — {nom_etu}"
        msg = f"Le justificatif du {row['date_seance']} ({row['libelle_matiere']}) a été refusé. Motif : {row['commentaire_admin'] or 'Non conforme'}."

    conn.execute(
        """INSERT INTO Notification (id_parent, id_etudiant, type_notif, titre, message, canal, lu, date_creation)
           VALUES (?, ?, 'JUSTIFICATIF', ?, ?, 'Application', 0, ?)""",
        (row["id_parent"], row["id_etudiant"], titre, msg, now_str),
    )


def notifier_publication_bulletins(conn, id_classe, periode):
    """Notifie les parents lors de la publication des bulletins d'une classe."""
    etudiants = conn.execute(
        "SELECT id_etudiant, nom, prenom, id_parent FROM Etudiant WHERE id_classe = ? AND actif = 1",
        (id_classe,),
    ).fetchall()
    now_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")

    for e in etudiants:
        if not e["id_parent"]:
            continue
        pref = _get_preferences_parent(conn, e["id_parent"])
        if not pref["publication_bulletin"]:
            continue
        titre = f"Bulletin disponible ({periode}) — {e['prenom']} {e['nom']}"
        msg = f"Le bulletin officiel USAT ({periode}) de {e['prenom']} {e['nom']} est publié et prêt à être imprimé."
        conn.execute(
            """INSERT INTO Notification (id_parent, id_etudiant, type_notif, titre, message, canal, lu, date_creation)
               VALUES (?, ?, 'BULLETIN', ?, ?, 'Application', 0, ?)""",
            (e["id_parent"], e["id_etudiant"], titre, msg, now_str),
        )


def compter_notifications_non_lues(conn, id_parent=None):
    """Retourne le nombre de notifications non lues (pour le badge rouge Smartphone Parent)."""
    if id_parent:
        row = conn.execute(
            "SELECT COUNT(*) AS nb FROM Notification WHERE id_parent = ? AND lu = 0",
            (id_parent,),
        ).fetchone()
    else:
        row = conn.execute("SELECT COUNT(*) AS nb FROM Notification WHERE lu = 0").fetchone()
    return row["nb"] if row else 0


def lister_etudiants_en_alerte_rg6(conn):
    """Retourne la liste des étudiants ayant atteint ou dépassé le seuil mensuel RG6."""
    seuil = get_parametre_int(conn, "seuil_alerte", 3)
    etudiants = conn.execute(
        """SELECT e.*, c.nom_classe
           FROM Etudiant e
           JOIN Classe c ON c.id_classe = e.id_classe
           WHERE e.actif = 1
           ORDER BY e.nom, e.prenom"""
    ).fetchall()

    alertes = []
    for e in etudiants:
        nb_nj = absences_nj_mois_courant(conn, e["id_etudiant"])
        if nb_nj >= seuil:
            d = dict(e)
            d["absences_nj_mois"] = nb_nj
            d["seuil_rg6"] = seuil
            alertes.append(d)
    return alertes
