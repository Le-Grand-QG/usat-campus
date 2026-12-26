from functools import wraps
from flask import Blueprint, flash, redirect, render_template, request, session, url_for
from werkzeug.security import check_password_hash

from database import get_connection, initialiser_base
from notifications import enregistrer_journal

auth_bp = Blueprint("auth", __name__)


def _redirect_par_role(role):
    if role in ("Administrateur", "Secretariat", "Direction"):
        return redirect(url_for("admin.dashboard"))
    if role == "Enseignant":
        return redirect(url_for("enseignant.appel"))
    if role == "Parent":
        return redirect(url_for("parent.smartphone"))
    return redirect(url_for("auth.login"))


def roles_requis(*roles_autorises):
    """Décorateur de contrôle d'accès par rôle (RBAC)."""
    def decorateur(f):
        @wraps(f)
        def wrapper(*args, **kwargs):
            role = session.get("role")
            if not role:
                flash("Veuillez vous connecter pour accéder à cette page.", "warning")
                return redirect(url_for("auth.login"))
            if role not in roles_autorises:
                flash(f"Accès refusé pour le rôle « {role} ».", "danger")
                return _redirect_par_role(role)
            return f(*args, **kwargs)
        return wrapper
    return decorateur


def _activer_simulateur_par_defaut():
    """Active le profil Administrateur en mode simulateur si aucune session n'est ouverte."""
    conn = get_connection()
    try:
        admin = conn.execute(
            "SELECT * FROM Utilisateur WHERE identifiant = 'admin' AND actif = 1"
        ).fetchone()
        if admin:
            session["user_id"] = admin["id_utilisateur"]
            session["identifiant"] = admin["identifiant"]
            session["nom_complet"] = admin["nom_complet"]
            session["role"] = admin["role"]
            session["mode_simulateur"] = True
            session["mode_connexion_reelle"] = False
    finally:
        conn.close()


@auth_bp.route("/")
def index():
    if session.get("mode_connexion_reelle") and not session.get("user_id"):
        return redirect(url_for("auth.login"))
    if not session.get("role"):
        _activer_simulateur_par_defaut()
    return _redirect_par_role(session.get("role"))


@auth_bp.route("/login", methods=["GET", "POST"])
def login():
    if request.method == "POST":
        identifiant = request.form.get("identifiant", "").strip()
        mot_de_passe = request.form.get("mot_de_passe", "")

        conn = get_connection()
        try:
            user = conn.execute(
                "SELECT * FROM Utilisateur WHERE identifiant = ? AND actif = 1",
                (identifiant,),
            ).fetchone()

            if not user or not check_password_hash(user["mot_de_passe_hache"], mot_de_passe):
                enregistrer_journal(
                    conn, None, identifiant or "Inconnu", "CONNEXION_ECHOUEE",
                    "Authentification", "Identifiant ou mot de passe incorrect (Test T1)"
                )
                conn.commit()
                flash("Identifiant ou mot de passe incorrect. Accès refusé.", "danger")
                return render_template("login.html")

            session.clear()
            session["user_id"] = user["id_utilisateur"]
            session["identifiant"] = user["identifiant"]
            session["nom_complet"] = user["nom_complet"]
            session["role"] = user["role"]
            session["mode_simulateur"] = False
            session["mode_connexion_reelle"] = True

            enregistrer_journal(
                conn, user["id_utilisateur"], user["nom_complet"],
                "CONNEXION", user["role"], "Connexion réelle réussie"
            )
            conn.commit()
            flash(f"Bienvenue, {user['nom_complet']} ({user['role']}).", "success")
            return _redirect_par_role(user["role"])
        finally:
            conn.close()

    return render_template("login.html")


@auth_bp.route("/connexion-reelle")
def connexion_reelle():
    """Bascule vers l'écran de connexion réelle (pour tester T1 en soutenance)."""
    session.clear()
    session["mode_connexion_reelle"] = True
    return redirect(url_for("auth.login"))


@auth_bp.route("/logout")
def logout():
    conn = get_connection()
    try:
        if session.get("user_id"):
            enregistrer_journal(
                conn, session.get("user_id"), session.get("nom_complet"),
                "DECONNEXION", session.get("role", ""), "Fermeture de session"
            )
            conn.commit()
    finally:
        conn.close()
    session.clear()
    session["mode_connexion_reelle"] = True
    flash("Vous êtes déconnecté.", "info")
    return redirect(url_for("auth.login"))


@auth_bp.route("/simulateur/<profil>")
def basculer_simulateur(profil):
    """Permet de basculer en 1 clic entre les rôles pendant la démonstration."""
    mapping = {
        "admin": "admin",
        "secretariat": "secretariat",
        "direction": "direction",
        "enseignant": "prof.diallo",
        "enseignant2": "prof.kouame",
        "parent": "parent.kone",
    }
    ident = mapping.get(profil, "admin")
    conn = get_connection()
    try:
        user = conn.execute(
            "SELECT * FROM Utilisateur WHERE identifiant = ? AND actif = 1",
            (ident,),
        ).fetchone()
        if not user:
            flash("Profil simulateur introuvable.", "danger")
            return redirect(url_for("auth.index"))

        session["user_id"] = user["id_utilisateur"]
        session["identifiant"] = user["identifiant"]
        session["nom_complet"] = user["nom_complet"]
        session["role"] = user["role"]
        session["mode_simulateur"] = True
        session["mode_connexion_reelle"] = False
    finally:
        conn.close()

    return _redirect_par_role(session["role"])


@auth_bp.route("/reset-demo", methods=["POST", "GET"])
def reset_demo():
    """Réinitialise complètement la base de démonstration ecole.db."""
    initialiser_base(forcer_reset=True)
    session.clear()
    _activer_simulateur_par_defaut()
    flash("Base de données USAT réinitialisée à l'état initial propre.", "success")
    return redirect(url_for("admin.dashboard"))
