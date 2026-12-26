import os
import time
from datetime import date, datetime
from flask import Blueprint, current_app, flash, redirect, render_template, request, session, url_for
from werkzeug.utils import secure_filename

from calculations import absences_nj_mois_courant, calculer_assiduite_etudiant, get_parametre_int, verifier_delai_justificatif_rg10
from database import get_connection
from notifications import enregistrer_journal
from routes.auth import roles_requis

parent_bp = Blueprint("parent", __name__)

EXTENSIONS_DOCS = {"pdf", "png", "jpg", "jpeg"}


def _get_parent_actif(conn):
    uid = session.get("user_id")
    parent = conn.execute("SELECT * FROM Parent WHERE id_utilisateur = ?", (uid,)).fetchone()
    if not parent:
        parent = conn.execute("SELECT * FROM Parent ORDER BY id_parent LIMIT 1").fetchone()
    return parent


@parent_bp.route("/parent/smartphone")
@roles_requis("Parent", "Administrateur")
def smartphone():
    onglet = request.args.get("onglet", "alertes")
    conn = get_connection()
    try:
        parent = _get_parent_actif(conn)
        if not parent:
            flash("Aucun profil parent configuré.", "warning")
            return redirect(url_for("admin.dashboard"))

        pid = parent["id_parent"]
        enfants = conn.execute(
            """SELECT e.*, c.nom_classe
               FROM Etudiant e
               JOIN Classe c ON c.id_classe = e.id_classe
               WHERE e.id_parent = ? AND e.actif = 1
               ORDER BY e.nom, e.prenom""",
            (pid,),
        ).fetchall()

        seuil_alerte = get_parametre_int(conn, "seuil_alerte", 3)
        delai_rg10 = get_parametre_int(conn, "delai_justificatif", 7)

        enfants_details = []
        absences_a_justifier = []
        bulletins = []

        for enf in enfants:
            eid = enf["id_etudiant"]
            assid = calculer_assiduite_etudiant(conn, eid)
            nb_nj_mois = absences_nj_mois_courant(conn, eid)
            enfants_details.append({
                **dict(enf),
                "assiduite": assid,
                "nb_nj_mois": nb_nj_mois,
                "en_alerte_rg6": nb_nj_mois >= seuil_alerte,
            })

            rows_abs = conn.execute(
                """SELECT p.id_presence, p.statut, p.minutes_retard, p.compte_absent_rg4,
                          s.date_seance, s.heure_debut, s.heure_fin, m.libelle_matiere,
                          j.id_justificatif, j.motif, j.statut_validation, j.hors_delai_rg10
                   FROM Presence p
                   JOIN Seance s ON s.id_seance = p.id_seance
                   JOIN Matiere m ON m.id_matiere = s.id_matiere
                   LEFT JOIN Justificatif j ON j.id_presence = p.id_presence
                   WHERE p.id_etudiant = ?
                     AND s.statut = 'Validee'
                     AND (p.statut = 'Absent' OR p.compte_absent_rg4 = 1)
                   ORDER BY s.date_seance DESC""",
                (eid,),
            ).fetchall()
            for r in rows_abs:
                d = dict(r)
                d["etudiant_nom"] = f"{enf['prenom']} {enf['nom']}"
                d["hors_delai_estime"] = verifier_delai_justificatif_rg10(r["date_seance"], date.today().isoformat(), delai_rg10)
                absences_a_justifier.append(d)

            rows_bul = conn.execute(
                """SELECT b.*, e.nom, e.prenom, c.nom_classe
                   FROM Bulletin b
                   JOIN Etudiant e ON e.id_etudiant = b.id_etudiant
                   JOIN Classe c ON c.id_classe = b.id_classe
                   WHERE b.id_etudiant = ? AND b.publie = 1
                   ORDER BY b.date_publication DESC""",
                (eid,),
            ).fetchall()
            bulletins.extend([dict(b) for b in rows_bul])

        notifications = conn.execute(
            "SELECT * FROM Notification WHERE id_parent = ? ORDER BY id_notification DESC LIMIT 20",
            (pid,),
        ).fetchall()
        nb_non_lues = sum(1 for n in notifications if n["lu"] == 0)

        pref = conn.execute("SELECT * FROM PreferenceParent WHERE id_parent = ?", (pid,)).fetchone()

        return render_template(
            "parent/smartphone.html",
            parent=parent,
            enfants=enfants_details,
            absences=absences_a_justifier,
            bulletins=bulletins,
            notifications=notifications,
            nb_non_lues=nb_non_lues,
            pref=pref,
            seuil_alerte=seuil_alerte,
            delai_rg10=delai_rg10,
            onglet=onglet,
        )
    finally:
        conn.close()


@parent_bp.route("/parent/justificatif/deposer", methods=["POST"])
@roles_requis("Parent", "Administrateur")
def deposer_justificatif():
    id_presence = request.form.get("id_presence")
    motif = request.form.get("motif", "").strip()
    if not id_presence or not motif:
        flash("Veuillez saisir un motif d'absence.", "danger")
        return redirect(url_for("parent.smartphone", onglet="assiduite"))

    conn = get_connection()
    try:
        pres = conn.execute(
            """SELECT p.*, s.date_seance, e.id_parent
               FROM Presence p
               JOIN Seance s ON s.id_seance = p.id_seance
               JOIN Etudiant e ON e.id_etudiant = p.id_etudiant
               WHERE p.id_presence = ?""",
            (id_presence,),
        ).fetchone()
        if not pres:
            flash("Absence introuvable.", "danger")
            return redirect(url_for("parent.smartphone", onglet="assiduite"))

        if conn.execute("SELECT 1 FROM Justificatif WHERE id_presence = ?", (id_presence,)).fetchone():
            flash("Un justificatif a déjà été déposé pour cette séance.", "warning")
            return redirect(url_for("parent.smartphone", onglet="assiduite"))

        doc_path = None
        fichier = request.files.get("document")
        if fichier and fichier.filename:
            nom_clean = secure_filename(fichier.filename)
            ext = nom_clean.rsplit(".", 1)[-1].lower() if "." in nom_clean else ""
            if ext in EXTENSIONS_DOCS:
                nom_final = f"justif_{int(time.time())}_{nom_clean}"
                fichier.save(os.path.join(current_app.config["UPLOAD_FOLDER"], nom_final))
                doc_path = f"/static/uploads/{nom_final}"

        delai = get_parametre_int(conn, "delai_justificatif", 7)
        today_str = date.today().isoformat()
        hors_delai = 1 if verifier_delai_justificatif_rg10(pres["date_seance"], today_str, delai) else 0

        conn.execute(
            """INSERT INTO Justificatif (id_presence, motif, document, date_depot, hors_delai_rg10, statut_validation)
               VALUES (?, ?, ?, ?, ?, 'En attente')""",
            (id_presence, motif, doc_path, datetime.now().strftime("%Y-%m-%d %H:%M:%S"), hors_delai),
        )
        enregistrer_journal(
            conn, session.get("user_id"), session.get("nom_complet"),
            "DEPOT_JUSTIFICATIF", f"Présence #{id_presence}",
            f"Motif envoyé (Hors délai RG10={hors_delai})"
        )
        conn.commit()
        flash(
            "Justificatif envoyé au secrétariat (attention : déposé hors délai RG10)."
            if hors_delai
            else "Justificatif envoyé au secrétariat pour validation (RG5).",
            "warning" if hors_delai else "success",
        )
    finally:
        conn.close()
    return redirect(url_for("parent.smartphone", onglet="assiduite"))


@parent_bp.route("/parent/notifications/lire", methods=["POST"])
@roles_requis("Parent", "Administrateur")
def marquer_notifications_lues():
    conn = get_connection()
    try:
        parent = _get_parent_actif(conn)
        if parent:
            conn.execute("UPDATE Notification SET lu = 1 WHERE id_parent = ?", (parent["id_parent"],))
            conn.commit()
            flash("Toutes les notifications ont été marquées comme lues.", "info")
    finally:
        conn.close()
    return redirect(url_for("parent.smartphone", onglet="alertes"))


@parent_bp.route("/parent/preferences", methods=["POST"])
@roles_requis("Parent", "Administrateur")
def sauvegarder_preferences():
    conn = get_connection()
    try:
        parent = _get_parent_actif(conn)
        if parent:
            sms = 1 if request.form.get("alerte_absence_sms") else 0
            email = 1 if request.form.get("alerte_absence_email") else 0
            push = 1 if request.form.get("alerte_rg6_push") else 0
            bul = 1 if request.form.get("publication_bulletin") else 0

            conn.execute(
                """INSERT INTO PreferenceParent (id_parent, alerte_absence_sms, alerte_absence_email, alerte_rg6_push, publication_bulletin)
                   VALUES (?, ?, ?, ?, ?)
                   ON CONFLICT(id_parent) DO UPDATE SET
                       alerte_absence_sms = excluded.alerte_absence_sms,
                       alerte_absence_email = excluded.alerte_absence_email,
                       alerte_rg6_push = excluded.alerte_rg6_push,
                       publication_bulletin = excluded.publication_bulletin""",
                (parent["id_parent"], sms, email, push, bul),
            )
            conn.commit()
            flash("Préférences de notifications enregistrées.", "success")
    finally:
        conn.close()
    return redirect(url_for("parent.smartphone", onglet="preferences"))
