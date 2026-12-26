from datetime import date, datetime
from flask import Blueprint, flash, redirect, render_template, request, session, url_for

from calculations import est_retard_compte_absent, get_parametre_int
from database import get_connection
from notifications import declencher_notifications_appel, enregistrer_journal
from routes.auth import roles_requis

enseignant_bp = Blueprint("enseignant", __name__)


def _get_enseignant_connecte(conn):
    uid = session.get("user_id")
    return conn.execute("SELECT * FROM Enseignant WHERE id_utilisateur = ?", (uid,)).fetchone()


@enseignant_bp.route("/enseignant/appel")
@roles_requis("Enseignant", "Administrateur")
def appel():
    conn = get_connection()
    try:
        prof = _get_enseignant_connecte(conn)
        est_admin = session.get("role") == "Administrateur"

        if est_admin:
            seances = conn.execute(
                """SELECT s.*, c.nom_classe, m.libelle_matiere, e.nom || ' ' || e.prenom AS nom_prof
                   FROM Seance s
                   JOIN Classe c ON c.id_classe = s.id_classe
                   JOIN Matiere m ON m.id_matiere = s.id_matiere
                   JOIN Enseignant e ON e.id_enseignant = s.id_enseignant
                   WHERE s.statut != 'Annulee'
                   ORDER BY CASE WHEN s.date_seance = ? THEN 0 ELSE 1 END, s.date_seance DESC, s.heure_debut""",
                (date.today().isoformat(),),
            ).fetchall()
        elif prof:
            seances = conn.execute(
                """SELECT s.*, c.nom_classe, m.libelle_matiere, e.nom || ' ' || e.prenom AS nom_prof
                   FROM Seance s
                   JOIN Classe c ON c.id_classe = s.id_classe
                   JOIN Matiere m ON m.id_matiere = s.id_matiere
                   JOIN Enseignant e ON e.id_enseignant = s.id_enseignant
                   WHERE s.id_enseignant = ? AND s.statut != 'Annulee'
                   ORDER BY CASE WHEN s.date_seance = ? THEN 0 ELSE 1 END, s.date_seance DESC, s.heure_debut""",
                (prof["id_enseignant"], date.today().isoformat()),
            ).fetchall()
        else:
            seances = []

        id_seance_param = request.args.get("id_seance")
        seance_active = None
        if id_seance_param:
            seance_active = conn.execute(
                """SELECT s.*, c.nom_classe, m.libelle_matiere, e.nom || ' ' || e.prenom AS nom_prof
                   FROM Seance s
                   JOIN Classe c ON c.id_classe = s.id_classe
                   JOIN Matiere m ON m.id_matiere = s.id_matiere
                   JOIN Enseignant e ON e.id_enseignant = s.id_enseignant
                   WHERE s.id_seance = ?""",
                (id_seance_param,),
            ).fetchone()
            # RG7 / Test T7 : un enseignant ne peut ouvrir que ses propres séances
            if seance_active and not est_admin and (not prof or seance_active["id_enseignant"] != prof["id_enseignant"]):
                flash("RG7 : accès refusé. Vous ne pouvez faire l'appel que de vos propres séances.", "danger")
                return redirect(url_for("enseignant.appel"))
        elif seances:
            # Pré-sélectionner la première séance Planifiée, sinon la première
            planifiees = [s for s in seances if s["statut"] == "Planifiee"]
            seance_active = planifiees[0] if planifiees else seances[0]

        etudiants = []
        presences_map = {}
        if seance_active:
            etudiants = conn.execute(
                "SELECT * FROM Etudiant WHERE id_classe = ? AND actif = 1 ORDER BY nom, prenom",
                (seance_active["id_classe"],),
            ).fetchall()
            rows_p = conn.execute(
                "SELECT * FROM Presence WHERE id_seance = ?", (seance_active["id_seance"],)
            ).fetchall()
            presences_map = {r["id_etudiant"]: dict(r) for r in rows_p}

        seuil_retard = get_parametre_int(conn, "seuil_retard", 30)
        return render_template(
            "enseignant/appel.html",
            seances=seances,
            seance_active=seance_active,
            etudiants=etudiants,
            presences_map=presences_map,
            seuil_retard=seuil_retard,
            aujourd_hui=date.today().isoformat(),
        )
    finally:
        conn.close()


@enseignant_bp.route("/enseignant/appel/valider/<int:id_seance>", methods=["POST"])
@roles_requis("Enseignant", "Administrateur")
def valider_appel(id_seance):
    conn = get_connection()
    try:
        seance = conn.execute("SELECT * FROM Seance WHERE id_seance = ?", (id_seance,)).fetchone()
        if not seance:
            flash("Séance introuvable.", "danger")
            return redirect(url_for("enseignant.appel"))

        prof = _get_enseignant_connecte(conn)
        if session.get("role") != "Administrateur":
            if not prof or seance["id_enseignant"] != prof["id_enseignant"]:
                flash("RG7 : vous n'êtes pas autorisé à valider la séance d'un collègue.", "danger")
                return redirect(url_for("enseignant.appel"))

        # RG8 / Test T3 : refus si déjà validée et verrouillée
        if seance["statut"] == "Validee" or seance["valide"] == 1:
            flash("RG8 : cette séance est déjà validée et verrouillée (aucun doublon autorisé).", "danger")
            return redirect(url_for("enseignant.appel", id_seance=id_seance))

        if seance["statut"] == "Annulee":
            flash("RG11 : impossible de valider une séance annulée.", "danger")
            return redirect(url_for("enseignant.appel", id_seance=id_seance))

        etudiants = conn.execute(
            "SELECT id_etudiant FROM Etudiant WHERE id_classe = ? AND actif = 1",
            (seance["id_classe"],),
        ).fetchall()
        if not etudiants:
            flash("Aucun étudiant actif dans cette classe.", "warning")
            return redirect(url_for("enseignant.appel", id_seance=id_seance))

        seuil_retard = get_parametre_int(conn, "seuil_retard", 30)
        now_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")

        # Transaction atomique (tout est enregistré ou rien)
        conn.execute("BEGIN")
        for e in etudiants:
            eid = e["id_etudiant"]
            statut = request.form.get(f"statut_{eid}", "Présent")
            if statut not in ("Présent", "Absent", "Retard"):
                statut = "Présent"

            minutes = 0
            if statut == "Retard":
                try:
                    minutes = max(0, int(request.form.get(f"minutes_{eid}", 0) or 0))
                except ValueError:
                    minutes = 0

            compte_rg4 = 1 if (statut == "Retard" and est_retard_compte_absent(minutes, seuil_retard)) else 0

            conn.execute(
                """
                INSERT INTO Presence (id_seance, id_etudiant, statut, minutes_retard, compte_absent_rg4, date_saisie)
                VALUES (?, ?, ?, ?, ?, ?)
                ON CONFLICT(id_seance, id_etudiant) DO UPDATE SET
                    statut = excluded.statut,
                    minutes_retard = excluded.minutes_retard,
                    compte_absent_rg4 = excluded.compte_absent_rg4,
                    date_saisie = excluded.date_saisie
                """,
                (id_seance, eid, statut, minutes, compte_rg4, now_str),
            )

        conn.execute(
            "UPDATE Seance SET statut = 'Validee', valide = 1, date_validation = ? WHERE id_seance = ?",
            (now_str, id_seance),
        )

        declencher_notifications_appel(conn, id_seance)
        enregistrer_journal(
            conn, session.get("user_id"), session.get("nom_complet"),
            "VALIDATION_APPEL", f"Séance #{id_seance}",
            f"{len(etudiants)} lignes enregistrées en transaction"
        )
        conn.commit()
        flash(f"Appel validé et verrouillé ({len(etudiants)} étudiants enregistrés). Alertes mises à jour.", "success")
    except Exception as exc:
        conn.rollback()
        flash(f"Erreur transactionnelle lors de l'enregistrement : {exc}", "danger")
    finally:
        conn.close()

    return redirect(url_for("enseignant.appel", id_seance=id_seance))


@enseignant_bp.route("/enseignant/notes")
@roles_requis("Enseignant", "Administrateur")
def notes():
    conn = get_connection()
    try:
        prof = _get_enseignant_connecte(conn)
        est_admin = session.get("role") == "Administrateur"

        if est_admin:
            evaluations = conn.execute(
                """SELECT ev.*, c.nom_classe, m.libelle_matiere
                   FROM Evaluation ev
                   JOIN Classe c ON c.id_classe = ev.id_classe
                   JOIN Matiere m ON m.id_matiere = ev.id_matiere
                   ORDER BY ev.date_eval DESC"""
            ).fetchall()
        elif prof:
            evaluations = conn.execute(
                """SELECT ev.*, c.nom_classe, m.libelle_matiere
                   FROM Evaluation ev
                   JOIN Classe c ON c.id_classe = ev.id_classe
                   JOIN Matiere m ON m.id_matiere = ev.id_matiere
                   WHERE ev.id_enseignant = ?
                   ORDER BY ev.date_eval DESC""",
                (prof["id_enseignant"],),
            ).fetchall()
        else:
            evaluations = []

        id_eval = request.args.get("id_evaluation")
        eval_active = None
        if id_eval:
            eval_active = conn.execute(
                """SELECT ev.*, c.nom_classe, m.libelle_matiere
                   FROM Evaluation ev
                   JOIN Classe c ON c.id_classe = ev.id_classe
                   JOIN Matiere m ON m.id_matiere = ev.id_matiere
                   WHERE ev.id_evaluation = ?""",
                (id_eval,),
            ).fetchone()
        elif evaluations:
            eval_active = evaluations[0]

        etudiants = []
        notes_map = {}
        if eval_active:
            etudiants = conn.execute(
                "SELECT * FROM Etudiant WHERE id_classe = ? AND actif = 1 ORDER BY nom, prenom",
                (eval_active["id_classe"],),
            ).fetchall()
            rows_n = conn.execute(
                "SELECT * FROM Note WHERE id_evaluation = ?", (eval_active["id_evaluation"],)
            ).fetchall()
            notes_map = {r["id_etudiant"]: dict(r) for r in rows_n}

        classes = conn.execute("SELECT * FROM Classe ORDER BY nom_classe").fetchall()
        matieres = conn.execute("SELECT * FROM Matiere ORDER BY libelle_matiere").fetchall()
        return render_template(
            "enseignant/notes.html",
            evaluations=evaluations,
            eval_active=eval_active,
            etudiants=etudiants,
            notes_map=notes_map,
            classes=classes,
            matieres=matieres,
            aujourd_hui=date.today().isoformat(),
        )
    finally:
        conn.close()


@enseignant_bp.route("/enseignant/notes/creer", methods=["POST"])
@roles_requis("Enseignant", "Administrateur")
def creer_evaluation():
    conn = get_connection()
    try:
        prof = _get_enseignant_connecte(conn)
        id_enseignant = prof["id_enseignant"] if prof else conn.execute("SELECT id_enseignant FROM Enseignant LIMIT 1").fetchone()[0]

        id_classe = request.form.get("id_classe")
        id_matiere = request.form.get("id_matiere")
        titre = request.form.get("titre", "").strip()
        type_eval = request.form.get("type_eval", "Devoir")
        coef = float(request.form.get("coefficient", 1.0) or 1.0)
        date_eval = request.form.get("date_eval") or date.today().isoformat()
        periode = request.form.get("periode", "Semestre 1")

        if not titre:
            flash("Le titre de l'évaluation est requis.", "danger")
            return redirect(url_for("enseignant.notes"))

        cur = conn.execute(
            """INSERT INTO Evaluation (id_classe, id_matiere, id_enseignant, titre, type_eval, coefficient, date_eval, periode)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
            (id_classe, id_matiere, id_enseignant, titre, type_eval, coef, date_eval, periode),
        )
        new_id = cur.lastrowid
        enregistrer_journal(
            conn, session.get("user_id"), session.get("nom_complet"),
            "CREATION_EVALUATION", titre, f"Classe #{id_classe}, Coef {coef}"
        )
        conn.commit()
        flash(f"Évaluation « {titre} » créée.", "success")
        return redirect(url_for("enseignant.notes", id_evaluation=new_id))
    finally:
        conn.close()


@enseignant_bp.route("/enseignant/notes/enregistrer/<int:id_evaluation>", methods=["POST"])
@roles_requis("Enseignant", "Administrateur")
def enregistrer_notes(id_evaluation):
    conn = get_connection()
    try:
        ev = conn.execute("SELECT * FROM Evaluation WHERE id_evaluation = ?", (id_evaluation,)).fetchone()
        if not ev:
            flash("Évaluation introuvable.", "danger")
            return redirect(url_for("enseignant.notes"))

        etudiants = conn.execute(
            "SELECT id_etudiant FROM Etudiant WHERE id_classe = ? AND actif = 1",
            (ev["id_classe"],),
        ).fetchall()
        now_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")

        conn.execute("BEGIN")
        for e in etudiants:
            eid = e["id_etudiant"]
            val_str = request.form.get(f"note_{eid}", "").strip()
            if val_str == "":
                continue
            val = float(val_str.replace(",", "."))
            if val < 0 or val > 20:
                raise ValueError("Les notes doivent être comprises entre 0 et 20.")
            obs = request.form.get(f"obs_{eid}", "").strip()

            conn.execute(
                """INSERT INTO Note (id_evaluation, id_etudiant, valeur, observation, date_saisie)
                   VALUES (?, ?, ?, ?, ?)
                   ON CONFLICT(id_evaluation, id_etudiant) DO UPDATE SET
                       valeur = excluded.valeur,
                       observation = excluded.observation,
                       date_saisie = excluded.date_saisie""",
                (id_evaluation, eid, round(val, 2), obs, now_str),
            )
        enregistrer_journal(
            conn, session.get("user_id"), session.get("nom_complet"),
            "SAISIE_NOTES", f"Évaluation #{id_evaluation}", "Notes enregistrées"
        )
        conn.commit()
        flash("Notes enregistrées avec succès.", "success")
    except Exception as exc:
        conn.rollback()
        flash(f"Erreur lors de l'enregistrement des notes : {exc}", "danger")
    finally:
        conn.close()
    return redirect(url_for("enseignant.notes", id_evaluation=id_evaluation))
