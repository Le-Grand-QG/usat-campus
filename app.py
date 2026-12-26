import os
from flask import Flask, session

from database import BASE_DIR, get_connection, initialiser_base
from notifications import compter_notifications_non_lues
from routes.admin import admin_bp
from routes.auth import auth_bp
from routes.enseignant import enseignant_bp
from routes.parent import parent_bp

app = Flask(__name__)
app.config["SECRET_KEY"] = os.environ.get("USAT_SECRET_KEY", "usat-campus-secret-2026-dev")
app.config["UPLOAD_FOLDER"] = os.path.join(BASE_DIR, "static", "uploads")
app.config["MAX_CONTENT_LENGTH"] = 5 * 1024 * 1024  # 5 Mo max par pièce jointe

os.makedirs(app.config["UPLOAD_FOLDER"], exist_ok=True)

# Initialisation automatique de la base au premier démarrage
initialiser_base(forcer_reset=False)

# Enregistrement des modules de routes
app.register_blueprint(auth_bp)
app.register_blueprint(admin_bp)
app.register_blueprint(enseignant_bp)
app.register_blueprint(parent_bp)


@app.context_processor
def injecter_contexte_global():
    """Variables disponibles dans tous les templates HTML (barre du haut, badge parent, etc.)."""
    conn = get_connection()
    try:
        # Si connecté en Parent réel : badge de ce parent ; sinon badge du parent démo M. KONE
        id_parent_badge = None
        if session.get("role") == "Parent" and session.get("user_id"):
            p = conn.execute(
                "SELECT id_parent FROM Parent WHERE id_utilisateur = ?",
                (session["user_id"],),
            ).fetchone()
            id_parent_badge = p["id_parent"] if p else None
        else:
            p = conn.execute(
                """SELECT p.id_parent FROM Parent p
                   JOIN Utilisateur u ON u.id_utilisateur = p.id_utilisateur
                   WHERE u.identifiant = 'parent.kone'"""
            ).fetchone()
            id_parent_badge = p["id_parent"] if p else None

        nb_notifs_parent = compter_notifications_non_lues(conn, id_parent_badge)
    finally:
        conn.close()

    return {
        "user_role": session.get("role", ""),
        "user_nom": session.get("nom_complet", "Visiteur"),
        "mode_simulateur": session.get("mode_simulateur", True),
        "nb_notifs_parent": nb_notifs_parent,
    }


if __name__ == "__main__":
    print("🚀 Serveur USAT démarré sur : http://127.0.0.1:5000")
    app.run(debug=True, host="127.0.0.1", port=5000)
