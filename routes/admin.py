import csv
import io
import os
import time
from datetime import datetime
from flask import (
    Blueprint, Response, current_app, flash, redirect,
    render_template, request, session, url_for
)
from werkzeug.utils import secure_filename

from calculations import (
    calculer_assiduite_etudiant,
    calculer_classement_etudiant if False else None,
)
from calculations import (
    calculer_moyenne_etudiant,
    calculer_stats_classe,
    generer_bulletins_classe,
    get_parametre_int,
    verifier_conflit_seance_rg12,
)
from database import generer_portrait_svg, get_connection
from notifications import (
    enregistrer_journal,
    lister_etudiants_en_alerte_rg6,
    notifier_decision_justificatif,
    notifier_publication_bulletins,
)
from routes.auth import roles_requis

admin_bp = Blueprint("admin", __name__)

EXTENSIONS_IMAGES = {"png", "jpg", "jpeg", "webp"}


def _verifier_ecriture_autorisee():
    """Le rôle Direction est strictement en lecture seule (Section 2 du dossier)."""
    if session.get("role") == "Direction":
        flash("Action refusée : le profil Direction est en lecture seule.", "warning")
        return False
    return True


def _sauvegarder_photo(file_storage):
    if not file_storage or not file_storage.filename:
        return None
    nom_clean = secure_filename(file_storage.filename)
    ext = nom_clean.rsplit(".", 1)[-1].lower() if "." in nom_clean else ""
    if ext not in EXTENSIONS_IMAGES:
        return None
    nom_final = f"etu_{int(time.time())}_{nom_clean}"
    chemin = os.path.join(current_app.config["UPLOAD_FOLDER"], nom_final)
    file_storage.save(chemin)
    return f"/static/uploads/{nom_final}"


@admin_bp.route("/admin/dashboard")
@roles_requis("Administrateur", "Secretariat", "Direction")
def dashboard():
    conn = get_connection()
    try:
        nb_etudiants = conn.execute("SELECT COUNT(*) FROM Etudiant WHERE actif = 1").fetchone()[0]
        nb_seances_total = conn.execute("SELECT COUNT(*) FROM Seance WHERE statut != 'Annulee'").fetchone()[0]
        nb_seances_validees = conn.execute("SELECT COUNT(*) FROM Seance WHERE statut = 'Validee'").fetchone()[0]
        nb_justif_attente = conn.execute("SELECT COUNT(*) FROM Justificatif WHERE statut_validation = 'En attente'").fetchone()[0]

        classes = conn.execute(
            """SELECT c.*, f.libelle AS nom_filiere
               FROM Classe c
               JOIN Filiere f ON f.id_filiere = c.id_filiere
               ORDER BY c.nom_classe"""
        ).fetchall()

        stats_classes = []
        somme_taux = 0.0
        for c in classes:
            st = calculer_stats_classe(conn, c["id_classe"])
            somme_taux += st["taux_assiduite"]
            stats_classes.append({**dict(c), **st})

        taux_global = round(somme_taux / len(classes), 1) if classes else 100.0
        alertes_rg6 = lister_etudiants_en_alerte_rg6(conn)
        seuil_alerte = get_parametre_int(conn, "seuil_alerte", 3)

        seances_recentes = conn.execute(
            """SELECT s.*, c.nom_classe, m.libelle_matiere, e.nom || ' ' || e.prenom AS nom_prof
               FROM Seance s
               JOIN Classe c ON c.id_classe = s.id_classe
               JOIN Matiere m ON m.id_matiere = s.id_matiere
               JOIN Enseignant e ON e.id_enseignant = s.id_enseignant
               ORDER BY s.date_seance DESC, s.heure_debut ASC
               LIMIT 6"""
        ).fetchall()

        return render_template(
            "admin/dashboard.html",
            nb_etudiants=nb_etudiants,
            taux_global=taux_global,
            nb_seances_validees=nb_seances_validees,
            nb_seances_total=nb_seances_total,
            nb_justif_attente=nb_justif_attente,
            alertes_rg6=alertes_rg6,
            seuil_alerte=seuil_alerte,
            stats_classes=stats_classes,
            seances_recentes=seances_recentes,
        )
    finally:
        conn.close()


@admin_bp.route("/admin/etudiants")
@roles_requis("Administrateur", "Secretariat", "Direction")
def etudiants():
    q = request.args.get("q", "").strip()
    id_classe = request.args.get("id_classe", "").strip()
    afficher_inactifs = request.args.get("inactifs", "0") == "1"

    conn = get_connection()
    try:
        sql = """
            SELECT e.*, c.nom_classe, p.nom || ' ' || p.prenom AS nom_parent, p.telephone AS tel_parent
            FROM Etudiant e
            JOIN Classe c ON c.id_classe = e.id_classe
            LEFT JOIN Parent p ON p.id_parent = e.id_parent
            WHERE 1=1
        """
        params = []
        if not afficher_inactifs:
            sql += " AND e.actif = 1"
        if id_classe:
            sql += " AND e.id_classe = ?"
            params.append(id_classe)
        if q:
            sql += " AND (e.matricule LIKE ? OR e.nom LIKE ? OR e.prenom LIKE ?)"
            like = f"%{q}%"
            params.extend([like, like, like])
        sql += " ORDER BY e.actif DESC, e.nom, e.prenom"

        rows = conn.execute(sql, params).fetchall()
        seuil_alerte = get_parametre_int(conn, "seuil_alerte", 3)
        liste = []
        for r in rows:
            st = calculer_assiduite_etudiant(conn, r["id_etudiant"])
            d = dict(r)
            d["assiduite"] = st
            d["alerte_rg6"] = st["absences_non_justifiees"] >= seuil_alerte
            liste.append(d)

        classes = conn.execute("SELECT * FROM Classe ORDER BY nom_classe").fetchall()
        parents = conn.execute("SELECT * FROM Parent ORDER BY nom, prenom").fetchall()
        return render_template(
            "admin/etudiants.html",
            etudiants=liste,
            classes=classes,
            parents=parents,
            q=q,
            id_classe_filtre=id_classe,
            afficher_inactifs=afficher_inactifs,
            seuil_alerte=seuil_alerte,
        )
    finally:
        conn.close()


@admin_bp.route("/admin/etudiants/ajouter", methods=["POST"])
@roles_requis("Administrateur", "Secretariat")
def ajouter_etudiant():
    if not _verifier_ecriture_autorisee():
        return redirect(url_for("admin.etudiants"))

    matricule = request.form.get("matricule", "").strip().upper()
    nom = request.form.get("nom", "").strip().upper()
    prenom = request.form.get("prenom", "").strip().title()
    date_naissance = request.form.get("date_naissance", "").strip()
    contact = request.form.get("contact", "").strip()
    id_classe = request.form.get("id_classe")
    id_parent = request.form.get("id_parent") or None

    if not matricule or not nom or not prenom or not id_classe:
        flash("Matricule, nom, prénom et classe sont obligatoires.", "danger")
        return redirect(url_for("admin.etudiants"))

    photo_path = _sauvegarder_photo(request.files.get("photo"))
    if not photo_path:
        photo_path = generer_portrait_svg(nom, prenom)

    conn = get_connection()
    try:
        existe = conn.execute("SELECT 1 FROM Etudiant WHERE matricule = ?", (matricule,)).fetchone()
        if existe:
            flash(f"Le matricule {matricule} existe déjà.", "danger")
            return redirect(url_for("admin.etudiants"))

        conn.execute(
            """INSERT INTO Etudiant (matricule, nom, prenom, date_naissance, contact, id_parent, photo, id_classe, actif)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, 1)""",
            (matricule, nom, prenom, date_naissance, contact, id_parent, photo_path, id_classe),
        )
        enregistrer_journal(
            conn, session.get("user_id"), session.get("nom_complet"),
            "AJOUT_ETUDIANT", matricule, f"Création de {prenom} {nom}"
        )
        conn.commit()
        flash(f"Étudiant {prenom} {nom} ({matricule}) ajouté.", "success")
    finally:
        conn.close()
    return redirect(url_for("admin.etudiants"))


@admin_bp.route("/admin/etudiants/supprimer/<int:id_etudiant>", methods=["POST"])
@roles_requis("Administrateur", "Secretariat")
def supprimer_etudiant(id_etudiant):
    """RG9 / Test T8 : on ne supprime jamais un étudiant ayant des présences ou notes -> désactivation."""
    if not _verifier_ecriture_autorisee():
        return redirect(url_for("admin.etudiants"))

    conn = get_connection()
    try:
        etu = conn.execute("SELECT * FROM Etudiant WHERE id_etudiant = ?", (id_etudiant,)).fetchone()
        if not etu:
            flash("Étudiant introuvable.", "danger")
            return redirect(url_for("admin.etudiants"))

        nb_pres = conn.execute("SELECT COUNT(*) FROM Presence WHERE id_etudiant = ?", (id_etudiant,)).fetchone()[0]
        nb_notes = conn.execute("SELECT COUNT(*) FROM Note WHERE id_etudiant = ?", (id_etudiant,)).fetchone()[0]

        if nb_pres > 0 or nb_notes > 0:
            conn.execute("UPDATE Etudiant SET actif = 0 WHERE id_etudiant = ?", (id_etudiant,))
            enregistrer_journal(
                conn, session.get("user_id"), session.get("nom_complet"),
                "DESACTIVATION_RG9", etu["matricule"],
                f"Suppression refusée ({nb_pres} présences, {nb_notes} notes) -> Actif=0"
            )
            conn.commit()
            flash(
                f"RG9 : {etu['prenom']} {etu['nom']} possède un historique ({nb_pres} présences). "
                "Suppression physique refusée : l'étudiant a été désactivé sans perte de données.",
                "warning",
            )
        else:
            conn.execute("DELETE FROM Etudiant WHERE id_etudiant = ?", (id_etudiant,))
            enregistrer_journal(
                conn, session.get("user_id"), session.get("nom_complet"),
                "SUPPRESSION_ETUDIANT", etu["matricule"], f"Suppression sans historique de {etu['prenom']} {etu['nom']}"
            )
            conn.commit()
            flash(f"Étudiant {etu['prenom']} {etu['nom']} supprimé définitivement (aucun historique).", "info")
    finally:
        conn.close()
    return redirect(url_for("admin.etudiants"))


@admin_bp.route("/admin/etudiants/reactiver/<int:id_etudiant>", methods=["POST"])
@roles_requis("Administrateur", "Secretariat")
def reactiver_etudiant(id_etudiant):
    if not _verifier_ecriture_autorisee():
        return redirect(url_for("admin.etudiants"))
    conn = get_connection()
    try:
        conn.execute("UPDATE Etudiant SET actif = 1 WHERE id_etudiant = ?", (id_etudiant,))
        enregistrer_journal(
            conn, session.get("user_id"), session.get("nom_complet"),
            "REACTIVATION_ETUDIANT", str(id_etudiant), "Statut Actif=1 rétabli"
        )
        conn.commit()
        flash("Étudiant réactivé.", "success")
    finally:
        conn.close()
    return redirect(url_for("admin.etudiants"))


@admin_bp.route("/admin/etudiants/import-csv", methods=["POST"])
@roles_requis("Administrateur", "Secretariat")
def import_csv_etudiants():
    if not _verifier_ecriture_autorisee():
        return redirect(url_for("admin.etudiants"))

    fichier = request.files.get("fichier_csv")
    id_classe = request.form.get("id_classe")
    if not fichier or not fichier.filename or not id_classe:
        flash("Veuillez sélectionner un fichier CSV et une classe cible.", "danger")
        return redirect(url_for("admin.etudiants"))

    contenu = fichier.read().decode("utf-8-sig", errors="replace")
    delimiteur = ";" if ";" in contenu.splitlines()[0] else ","
    lecteur = csv.DictReader(io.StringIO(contenu), delimiter=delimiteur)

    ajoutes = 0
    ignores = 0
    conn = get_connection()
    try:
        for ligne in lecteur:
            # Support tolérant des noms de colonnes CSV
            norm = {k.strip().lower(): (v or "").strip() for k, v in ligne.items() if k}
            mat = (norm.get("matricule") or "").upper()
            nom = (norm.get("nom") or "").upper()
            prenom = (norm.get("prenom") or norm.get("prénom") or "").title()
            contact = norm.get("contact") or ""
            ddn = norm.get("date_naissance") or norm.get("datenaissance") or ""
            if not mat or not nom or not prenom:
                ignores += 1
                continue
            if conn.execute("SELECT 1 FROM Etudiant WHERE matricule = ?", (mat,)).fetchone():
                ignores += 1
                continue
            svg = generer_portrait_svg(nom, prenom)
            conn.execute(
                """INSERT INTO Etudiant (matricule, nom, prenom, date_naissance, contact, photo, id_classe, actif)
                   VALUES (?, ?, ?, ?, ?, ?, ?, 1)""",
                (mat, nom, prenom, ddn, contact, svg, id_classe),
            )
            ajoutes += 1

        enregistrer_journal(
            conn, session.get("user_id"), session.get("nom_complet"),
            "IMPORT_CSV", f"Classe #{id_classe}", f"{ajoutes} ajoutés, {ignores} ignorés"
        )
        conn.commit()
        flash(f"Import CSV terminé : {ajoutes} étudiant(s) ajouté(s), {ignores} ignoré(s).", "success")
    finally:
        conn.close()
    return redirect(url_for("admin.etudiants"))


@admin_bp.route("/admin/export-presences-csv")
@roles_requis("Administrateur", "Secretariat", "Direction")
def export_presences_csv():
    conn = get_connection()
    try:
        rows = conn.execute(
            """SELECT s.date_seance, s.heure_debut, s.heure_fin, c.nom_classe, m.libelle_matiere,
                      e.matricule, e.nom, e.prenom, p.statut, p.minutes_retard,
                      p.compte_absent_rg4, COALESCE(j.statut_validation, 'Aucun') AS justificatif
               FROM Presence p
               JOIN Seance s ON s.id_seance = p.id_seance
               JOIN Etudiant e ON e.id_etudiant = p.id_etudiant
               JOIN Classe c ON c.id_classe = s.id_classe
               JOIN Matiere m ON m.id_matiere = s.id_matiere
               LEFT JOIN Justificatif j ON j.id_presence = p.id_presence
               ORDER BY s.date_seance DESC, c.nom_classe, e.nom"""
        ).fetchall()

        out = io.StringIO()
        writer = csv.writer(out, delimiter=";")
        writer.writerow([
            "Date", "Début", "Fin", "Classe", "Matière", "Matricule",
            "Nom", "Prénom", "Statut", "Minutes Retard", "Compté Absent RG4", "Justificatif"
        ])
        for r in rows:
            writer.writerow(list(r))

        bom = "\ufeff"
        return Response(
            bom + out.getvalue(),
            mimetype="text/csv; charset=utf-8",
            headers={"Content-Disposition": "attachment; filename=usat_presences.csv"},
        )
    finally:
        conn.close()


@admin_bp.route("/admin/seances")
@roles_requis("Administrateur", "Secretariat", "Direction")
def seances():
    conn = get_connection()
    try:
        liste = conn.execute(
            """SELECT s.*, c.nom_classe, m.libelle_matiere, e.nom || ' ' || e.prenom AS nom_prof
               FROM Seance s
               JOIN Classe c ON c.id_classe = s.id_classe
               JOIN Matiere m ON m.id_matiere = s.id_matiere
               JOIN Enseignant e ON e.id_enseignant = s.id_enseignant
               ORDER BY s.date_seance DESC, s.heure_debut ASC"""
        ).fetchall()
        classes = conn.execute("SELECT * FROM Classe ORDER BY nom_classe").fetchall()
        matieres = conn.execute("SELECT * FROM Matiere ORDER BY libelle_matiere").fetchall()
        enseignants = conn.execute("SELECT * FROM Enseignant ORDER BY nom, prenom").fetchall()
        return render_template(
            "admin/seances.html",
            seances=liste,
            classes=classes,
            matieres=matieres,
            enseignants=enseignants,
        )
    finally:
        conn.close()


@admin_bp.route("/admin/seances/ajouter", methods=["POST"])
@roles_requis("Administrateur", "Secretariat")
def ajouter_seance():
    if not _verifier_ecriture_autorisee():
        return redirect(url_for("admin.seances"))

    id_classe = request.form.get("id_classe")
    id_matiere = request.form.get("id_matiere")
    id_enseignant = request.form.get("id_enseignant")
    date_seance = request.form.get("date_seance", "").strip()
    heure_debut = request.form.get("heure_debut", "").strip()
    heure_fin = request.form.get("heure_fin", "").strip()
    salle = request.form.get("salle", "Salle USAT").strip()

    conn = get_connection()
    try:
        conflit = verifier_conflit_seance_rg12(conn, date_seance, heure_debut, heure_fin, id_classe, id_enseignant)
        if conflit:
            flash(conflit, "danger")
            return redirect(url_for("admin.seances"))

        conn.execute(
            """INSERT INTO Seance (id_classe, id_matiere, id_enseignant, date_seance, heure_debut, heure_fin, salle, statut, valide)
               VALUES (?, ?, ?, ?, ?, ?, ?, 'Planifiee', 0)""",
            (id_classe, id_matiere, id_enseignant, date_seance, heure_debut, heure_fin, salle),
        )
        enregistrer_journal(
            conn, session.get("user_id"), session.get("nom_complet"),
            "PLANIFICATION_SEANCE", date_seance, f"Classe #{id_classe}, {heure_debut}-{heure_fin}"
        )
        conn.commit()
        flash("Séance planifiée avec succès.", "success")
    finally:
        conn.close()
    return redirect(url_for("admin.seances"))


@admin_bp.route("/admin/seances/annuler/<int:id_seance>", methods=["POST"])
@roles_requis("Administrateur", "Secretariat")
def annuler_seance(id_seance):
    """RG11 : annule une séance (exclue des calculs d'assiduité)."""
    if not _verifier_ecriture_autorisee():
        return redirect(url_for("admin.seances"))

    conn = get_connection()
    try:
        conn.execute("UPDATE Seance SET statut = 'Annulee', valide = 0 WHERE id_seance = ?", (id_seance,))
        enregistrer_journal(
            conn, session.get("user_id"), session.get("nom_complet"),
            "ANNULATION_RG11", f"Séance #{id_seance}", "Séance annulée (exclue des taux)"
        )
        conn.commit()
        flash("Séance annulée (RG11 : exclue des calculs d'assiduité).", "info")
    finally:
        conn.close()
    return redirect(url_for("admin.seances"))


@admin_bp.route("/admin/seances/rouvrir/<int:id_seance>", methods=["POST"])
@roles_requis("Administrateur")
def rouvrir_seance(id_seance):
    """RG8 : seul l'Administrateur peut rouvrir une séance validée et verrouillée."""
    conn = get_connection()
    try:
        conn.execute(
            "UPDATE Seance SET statut = 'Planifiee', valide = 0, date_validation = NULL WHERE id_seance = ?",
            (id_seance,),
        )
        enregistrer_journal(
            conn, session.get("user_id"), session.get("nom_complet"),
            "REOUVERTURE_RG8", f"Séance #{id_seance}", "Séance déverrouillée par l'Administrateur"
        )
        conn.commit()
        flash(f"Séance #{id_seance} rouverte (RG8) et consignée dans le journal d'audit.", "warning")
    finally:
        conn.close()
    return redirect(url_for("admin.seances"))


@admin_bp.route("/admin/justificatifs")
@roles_requis("Administrateur", "Secretariat", "Direction")
def justificatifs():
    conn = get_connection()
    try:
        liste = conn.execute(
            """SELECT j.*, p.statut AS statut_presence, p.minutes_retard,
                      s.date_seance, s.heure_debut, s.heure_fin,
                      m.libelle_matiere, c.nom_classe,
                      e.matricule, e.nom, e.prenom,
                      u.nom_complet AS nom_validateur
               FROM Justificatif j
               JOIN Presence p ON p.id_presence = j.id_presence
               JOIN Seance s ON s.id_seance = p.id_seance
               JOIN Matiere m ON m.id_matiere = s.id_matiere
               JOIN Classe c ON c.id_classe = s.id_classe
               JOIN Etudiant e ON e.id_etudiant = p.id_etudiant
               LEFT JOIN Utilisateur u ON u.id_utilisateur = j.valide_par
               ORDER BY CASE j.statut_validation WHEN 'En attente' THEN 0 ELSE 1 END, j.date_depot DESC"""
        ).fetchall()
        delai_rg10 = get_parametre_int(conn, "delai_justificatif", 7)
        return render_template("admin/justificatifs.html", justificatifs=liste, delai_rg10=delai_rg10)
    finally:
        conn.close()


@admin_bp.route("/admin/justificatifs/<int:id_justificatif>/decider", methods=["POST"])
@roles_requis("Administrateur", "Secretariat")
def decider_justificatif(id_justificatif):
    """RG5 : valide ou refuse un justificatif et notifie le parent."""
    if not _verifier_ecriture_autorisee():
        return redirect(url_for("admin.justificatifs"))

    decision = request.form.get("decision")
    commentaire = request.form.get("commentaire_admin", "").strip()
    if decision not in ("Valide", "Refuse"):
        flash("Décision invalide.", "danger")
        return redirect(url_for("admin.justificatifs"))

    conn = get_connection()
    try:
        now_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        conn.execute(
            """UPDATE Justificatif
               SET statut_validation = ?, valide_par = ?, commentaire_admin = ?, date_validation = ?
               WHERE id_justificatif = ?""",
            (decision, session.get("user_id"), commentaire, now_str, id_justificatif),
        )
        notifier_decision_justificatif(conn, id_justificatif, decision)
        enregistrer_journal(
            conn, session.get("user_id"), session.get("nom_complet"),
            f"JUSTIFICATIF_{decision.upper()}", f"Justificatif #{id_justificatif}",
            commentaire or f"Décision RG5 : {decision}"
        )
        conn.commit()
        flash(
            "Justificatif validé (RG5 : l'absence est désormais justifiée)."
            if decision == "Valide"
            else "Justificatif refusé.",
            "success" if decision == "Valide" else "info",
        )
    finally:
        conn.close()
    return redirect(url_for("admin.justificatifs"))


@admin_bp.route("/admin/bulletins")
@roles_requis("Administrateur", "Secretariat", "Direction")
def bulletins():
    conn = get_connection()
    try:
        classes = conn.execute("SELECT * FROM Classe ORDER BY nom_classe").fetchall()
        id_classe = request.args.get("id_classe") or (str(classes[0]["id_classe"]) if classes else "")
        periode = request.args.get("periode", "Semestre 1")

        classement = []
        bulletins_existants = {}
        if id_classe:
            classement = generer_bulletins_classe(conn, int(id_classe), periode=periode, publier=False)
            rows_b = conn.execute(
                "SELECT id_etudiant, publie, date_publication FROM Bulletin WHERE id_classe = ? AND periode = ?",
                (id_classe, periode),
            ).fetchall()
            bulletins_existants = {r["id_etudiant"]: dict(r) for r in rows_b}

        return render_template(
            "admin/bulletins.html",
            classes=classes,
            id_classe_sel=int(id_classe) if id_classe else None,
            periode=periode,
            classement=classement,
            bulletins_existants=bulletins_existants,
        )
    finally:
        conn.close()


@admin_bp.route("/admin/bulletins/publier", methods=["POST"])
@roles_requis("Administrateur", "Secretariat")
def publier_bulletins():
    if not _verifier_ecriture_autorisee():
        return redirect(url_for("admin.bulletins"))

    id_classe = int(request.form.get("id_classe"))
    periode = request.form.get("periode", "Semestre 1")

    conn = get_connection()
    try:
        generer_bulletins_classe(conn, id_classe, periode=periode, publier=True)
        notifier_publication_bulletins(conn, id_classe, periode)
        enregistrer_journal(
            conn, session.get("user_id"), session.get("nom_complet"),
            "PUBLICATION_BULLETINS", f"Classe #{id_classe}", f"Bulletins {periode} publiés aux parents"
        )
        conn.commit()
        flash(f"Bulletins ({periode}) calculés et publiés sur l'espace Smartphone Parent !", "success")
    finally:
        conn.close()
    return redirect(url_for("admin.bulletins", id_classe=id_classe, periode=periode))


@admin_bp.route("/admin/parametres", methods=["GET", "POST"])
@roles_requis("Administrateur", "Secretariat", "Direction")
def parametres():
    conn = get_connection()
    try:
        if request.method == "POST":
            if session.get("role") != "Administrateur":
                flash("Seul l'Administrateur peut modifier les seuils RG4/RG6/RG10.", "danger")
                return redirect(url_for("admin.parametres"))

            for cle in ("seuil_retard", "seuil_alerte", "delai_justificatif"):
                val = request.form.get(cle, "").strip()
                if val.isdigit() and int(val) > 0:
                    conn.execute("UPDATE Parametre SET valeur = ? WHERE cle = ?", (val, cle))

            enregistrer_journal(
                conn, session.get("user_id"), session.get("nom_complet"),
                "MODIF_PARAMETRES", "Seuils RG4/RG6/RG10",
                f"Retard={request.form.get('seuil_retard')}, Alerte={request.form.get('seuil_alerte')}, Délai={request.form.get('delai_justificatif')}"
            )
            conn.commit()
            flash("Paramètres système mis à jour.", "success")
            return redirect(url_for("admin.parametres"))

        params = {r["cle"]: dict(r) for r in conn.execute("SELECT * FROM Parametre").fetchall()}
        journal = conn.execute("SELECT * FROM Journal ORDER BY id_journal DESC LIMIT 80").fetchall()
        utilisateurs = conn.execute("SELECT id_utilisateur, identifiant, nom_complet, role, actif FROM Utilisateur ORDER BY role").fetchall()
        return render_template("admin/parametres.html", params=params, journal=journal, utilisateurs=utilisateurs)
    finally:
        conn.close()


@admin_bp.route("/print/bulletin/<int:id_etudiant>")
@roles_requis("Administrateur", "Secretariat", "Direction", "Parent")
def imprimer_bulletin(id_etudiant):
    periode = request.args.get("periode", "Semestre 1")
    conn = get_connection()
    try:
        etu = conn.execute(
            """SELECT e.*, c.nom_classe, c.niveau, f.libelle AS filiere, a.libelle AS annee
               FROM Etudiant e
               JOIN Classe c ON c.id_classe = e.id_classe
               JOIN Filiere f ON f.id_filiere = c.id_filiere
               JOIN AnneeAcademique a ON a.id_annee = c.id_annee
               WHERE e.id_etudiant = ?""",
            (id_etudiant,),
        ).fetchone()
        if not etu:
            flash("Étudiant introuvable.", "danger")
            return redirect(url_for("admin.bulletins"))

        # S'assurer que le bulletin existe à jour
        generer_bulletins_classe(conn, etu["id_classe"], periode=periode, publier=False)
        bulletin = conn.execute(
            "SELECT * FROM Bulletin WHERE id_etudiant = ? AND periode = ?",
            (id_etudiant, periode),
        ).fetchone()
        moy_info = calculer_moyenne_etudiant(conn, id_etudiant, periode)
        assiduite = calculer_assiduite_etudiant(conn, id_etudiant)

        return render_template(
            "print/bulletin_pdf.html",
            etudiant=etu,
            bulletin=bulletin,
            matieres=moy_info["matieres"],
            assiduite=assiduite,
            periode=periode,
            date_edition=datetime.now().strftime("%d/%m/%Y"),
        )
    finally:
        conn.close()


@admin_bp.route("/print/etat/<type_etat>")
@roles_requis("Administrateur", "Secretariat", "Direction")
def imprimer_etat(type_etat):
    conn = get_connection()
    try:
        date_edition = datetime.now().strftime("%d/%m/%Y %H:%M")
        if type_etat == "liste_vierge":
            id_classe = request.args.get("id_classe")
            if not id_classe:
                c = conn.execute("SELECT id_classe FROM Classe ORDER BY nom_classe LIMIT 1").fetchone()
                id_classe = c["id_classe"] if c else 1
            classe = conn.execute("SELECT * FROM Classe WHERE id_classe = ?", (id_classe,)).fetchone()
            etudiants = conn.execute(
                "SELECT * FROM Etudiant WHERE id_classe = ? AND actif = 1 ORDER BY nom, prenom",
                (id_classe,),
            ).fetchall()
            return render_template(
                "print/etat_imprime.html",
                type_etat="liste_vierge",
                titre=f"Liste d'appel vierge de secours — {classe['nom_classe'] if classe else ''}",
                classe=classe,
                etudiants=etudiants,
                date_edition=date_edition,
            )

        if type_etat == "alertes_rg6":
            alertes = lister_etudiants_en_alerte_rg6(conn)
            seuil = get_parametre_int(conn, "seuil_alerte", 3)
            return render_template(
                "print/etat_imprime.html",
                type_etat="alertes_rg6",
                titre=f"Étudiants ayant atteint le seuil d'alerte RG6 ({seuil} absences NJ/mois)",
                alertes=alertes,
                seuil=seuil,
                date_edition=date_edition,
            )

        if type_etat == "releve_etudiant":
            id_etudiant = int(request.args.get("id_etudiant"))
            date_debut = request.args.get("date_debut", "").strip() or None
            date_fin = request.args.get("date_fin", "").strip() or None
            etu = conn.execute(
                """SELECT e.*, c.nom_classe
                   FROM Etudiant e JOIN Classe c ON c.id_classe = e.id_classe
                   WHERE e.id_etudiant = ?""",
                (id_etudiant,),
            ).fetchone()
            assiduite = calculer_assiduite_etudiant(conn, id_etudiant, date_debut, date_fin)
            sql = """
                SELECT s.date_seance, s.heure_debut, s.heure_fin, m.libelle_matiere,
                       p.statut, p.minutes_retard, p.compte_absent_rg4,
                       COALESCE(j.statut_validation, '-') AS statut_justif
                FROM Presence p
                JOIN Seance s ON s.id_seance = p.id_seance
                JOIN Matiere m ON m.id_matiere = s.id_matiere
                LEFT JOIN Justificatif j ON j.id_presence = p.id_presence
                WHERE p.id_etudiant = ? AND s.statut = 'Validee'
            """
            params = [id_etudiant]
            if date_debut:
                sql += " AND s.date_seance >= ?"
                params.append(date_debut)
            if date_fin:
                sql += " AND s.date_seance <= ?"
                params.append(date_fin)
            sql += " ORDER BY s.date_seance DESC"
            historique = conn.execute(sql, params).fetchall()
            return render_template(
                "print/etat_imprime.html",
                type_etat="releve_etudiant",
                titre=f"Relevé individuel d'assiduité — {etu['prenom']} {etu['nom']} ({etu['matricule']})",
                etudiant=etu,
                assiduite=assiduite,
                historique=historique,
                date_debut=date_debut,
                date_fin=date_fin,
                date_edition=date_edition,
            )

        flash("Type d'état imprimable inconnu.", "danger")
        return redirect(url_for("admin.dashboard"))
    finally:
        conn.close()
