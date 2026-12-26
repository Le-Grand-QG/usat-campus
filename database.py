import base64
import os
import sqlite3
from datetime import date, timedelta
from werkzeug.security import generate_password_hash

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
DB_PATH = os.path.join(BASE_DIR, "ecole.db")


def get_connection():
    """Ouvre une connexion SQLite configurée (clés étrangères + accès par nom de colonne)."""
    conn = sqlite3.connect(DB_PATH, timeout=15)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON;")
    return conn


def generer_portrait_svg(nom, prenom, couleur="#111642"):
    """Génère un avatar SVG encodé en base64 avec les initiales de l'étudiant."""
    initiales = f"{(prenom[:1] or 'E').upper()}{(nom[:1] or 'T').upper()}"
    svg = f"""<svg xmlns="http://www.w3.org/2000/svg" width="120" height="120" viewBox="0 0 120 120">
      <defs>
        <linearGradient id="g" x1="0%" y1="0%" x2="100%" y2="100%">
          <stop offset="0%" stop-color="{couleur}"/>
          <stop offset="100%" stop-color="#0DA63A"/>
        </linearGradient>
      </defs>
      <rect width="120" height="120" rx="60" fill="url(#g)"/>
      <text x="60" y="70" font-family="Segoe UI, Arial, sans-serif" font-size="42"
            font-weight="700" fill="#FFFFFF" text-anchor="middle">{initiales}</text>
    </svg>"""
    b64 = base64.b64encode(svg.encode("utf-8")).decode("ascii")
    return f"data:image/svg+xml;base64,{b64}"


def creer_tables(conn):
    """Crée les 18 tables et les index de performance du projet USAT."""
    conn.executescript(
        """
        -- 1. AnneeAcademique
        CREATE TABLE IF NOT EXISTS AnneeAcademique (
            id_annee INTEGER PRIMARY KEY AUTOINCREMENT,
            libelle TEXT NOT NULL UNIQUE,
            date_debut TEXT NOT NULL,
            date_fin TEXT NOT NULL,
            en_cours INTEGER NOT NULL DEFAULT 0
        );

        -- 2. Filiere
        CREATE TABLE IF NOT EXISTS Filiere (
            id_filiere INTEGER PRIMARY KEY AUTOINCREMENT,
            code TEXT NOT NULL UNIQUE,
            libelle TEXT NOT NULL
        );

        -- 3. Classe
        CREATE TABLE IF NOT EXISTS Classe (
            id_classe INTEGER PRIMARY KEY AUTOINCREMENT,
            nom_classe TEXT NOT NULL,
            id_filiere INTEGER NOT NULL,
            niveau TEXT NOT NULL,
            id_annee INTEGER NOT NULL,
            FOREIGN KEY (id_filiere) REFERENCES Filiere(id_filiere),
            FOREIGN KEY (id_annee) REFERENCES AnneeAcademique(id_annee)
        );

        -- 4. Matiere
        CREATE TABLE IF NOT EXISTS Matiere (
            id_matiere INTEGER PRIMARY KEY AUTOINCREMENT,
            code_matiere TEXT NOT NULL UNIQUE,
            libelle_matiere TEXT NOT NULL,
            coefficient REAL NOT NULL DEFAULT 1.0
        );

        -- 5. Utilisateur
        CREATE TABLE IF NOT EXISTS Utilisateur (
            id_utilisateur INTEGER PRIMARY KEY AUTOINCREMENT,
            identifiant TEXT NOT NULL UNIQUE,
            mot_de_passe_hache TEXT NOT NULL,
            nom_complet TEXT NOT NULL,
            role TEXT NOT NULL CHECK(role IN ('Administrateur', 'Secretariat', 'Direction', 'Enseignant', 'Parent')),
            actif INTEGER NOT NULL DEFAULT 1
        );

        -- 6. Enseignant
        CREATE TABLE IF NOT EXISTS Enseignant (
            id_enseignant INTEGER PRIMARY KEY AUTOINCREMENT,
            nom TEXT NOT NULL,
            prenom TEXT NOT NULL,
            specialite TEXT NOT NULL,
            contact TEXT,
            email TEXT,
            id_utilisateur INTEGER UNIQUE,
            FOREIGN KEY (id_utilisateur) REFERENCES Utilisateur(id_utilisateur)
        );

        -- 7. Parent
        CREATE TABLE IF NOT EXISTS Parent (
            id_parent INTEGER PRIMARY KEY AUTOINCREMENT,
            nom TEXT NOT NULL,
            prenom TEXT NOT NULL,
            telephone TEXT NOT NULL,
            email TEXT,
            id_utilisateur INTEGER UNIQUE,
            FOREIGN KEY (id_utilisateur) REFERENCES Utilisateur(id_utilisateur)
        );

        -- 8. Etudiant (RG1, RG9)
        CREATE TABLE IF NOT EXISTS Etudiant (
            id_etudiant INTEGER PRIMARY KEY AUTOINCREMENT,
            matricule TEXT NOT NULL UNIQUE,
            nom TEXT NOT NULL,
            prenom TEXT NOT NULL,
            date_naissance TEXT,
            contact TEXT,
            id_parent INTEGER,
            photo TEXT,
            id_classe INTEGER NOT NULL,
            actif INTEGER NOT NULL DEFAULT 1,
            FOREIGN KEY (id_parent) REFERENCES Parent(id_parent),
            FOREIGN KEY (id_classe) REFERENCES Classe(id_classe)
        );

        -- 9. Seance (RG7, RG8, RG11, RG12)
        CREATE TABLE IF NOT EXISTS Seance (
            id_seance INTEGER PRIMARY KEY AUTOINCREMENT,
            id_classe INTEGER NOT NULL,
            id_matiere INTEGER NOT NULL,
            id_enseignant INTEGER NOT NULL,
            date_seance TEXT NOT NULL,
            heure_debut TEXT NOT NULL,
            heure_fin TEXT NOT NULL,
            salle TEXT DEFAULT 'Salle A1',
            statut TEXT NOT NULL DEFAULT 'Planifiee' CHECK(statut IN ('Planifiee', 'Validee', 'Annulee')),
            valide INTEGER NOT NULL DEFAULT 0,
            date_validation TEXT,
            FOREIGN KEY (id_classe) REFERENCES Classe(id_classe),
            FOREIGN KEY (id_matiere) REFERENCES Matiere(id_matiere),
            FOREIGN KEY (id_enseignant) REFERENCES Enseignant(id_enseignant)
        );

        -- 10. Presence (RG2, RG3, RG4)
        CREATE TABLE IF NOT EXISTS Presence (
            id_presence INTEGER PRIMARY KEY AUTOINCREMENT,
            id_seance INTEGER NOT NULL,
            id_etudiant INTEGER NOT NULL,
            statut TEXT NOT NULL CHECK(statut IN ('Présent', 'Absent', 'Retard')),
            minutes_retard INTEGER NOT NULL DEFAULT 0,
            compte_absent_rg4 INTEGER NOT NULL DEFAULT 0,
            date_saisie TEXT NOT NULL,
            FOREIGN KEY (id_seance) REFERENCES Seance(id_seance) ON DELETE CASCADE,
            FOREIGN KEY (id_etudiant) REFERENCES Etudiant(id_etudiant),
            UNIQUE(id_seance, id_etudiant)
        );

        -- 11. Justificatif (RG5, RG10)
        CREATE TABLE IF NOT EXISTS Justificatif (
            id_justificatif INTEGER PRIMARY KEY AUTOINCREMENT,
            id_presence INTEGER NOT NULL UNIQUE,
            motif TEXT NOT NULL,
            document TEXT,
            date_depot TEXT NOT NULL,
            hors_delai_rg10 INTEGER NOT NULL DEFAULT 0,
            statut_validation TEXT NOT NULL DEFAULT 'En attente' CHECK(statut_validation IN ('En attente', 'Valide', 'Refuse')),
            valide_par INTEGER,
            commentaire_admin TEXT,
            date_validation TEXT,
            FOREIGN KEY (id_presence) REFERENCES Presence(id_presence) ON DELETE CASCADE,
            FOREIGN KEY (valide_par) REFERENCES Utilisateur(id_utilisateur)
        );

        -- 12. Evaluation
        CREATE TABLE IF NOT EXISTS Evaluation (
            id_evaluation INTEGER PRIMARY KEY AUTOINCREMENT,
            id_classe INTEGER NOT NULL,
            id_matiere INTEGER NOT NULL,
            id_enseignant INTEGER NOT NULL,
            titre TEXT NOT NULL,
            type_eval TEXT NOT NULL DEFAULT 'Devoir',
            coefficient REAL NOT NULL DEFAULT 1.0,
            date_eval TEXT NOT NULL,
            periode TEXT NOT NULL DEFAULT 'Semestre 1',
            FOREIGN KEY (id_classe) REFERENCES Classe(id_classe),
            FOREIGN KEY (id_matiere) REFERENCES Matiere(id_matiere),
            FOREIGN KEY (id_enseignant) REFERENCES Enseignant(id_enseignant)
        );

        -- 13. Note
        CREATE TABLE IF NOT EXISTS Note (
            id_note INTEGER PRIMARY KEY AUTOINCREMENT,
            id_evaluation INTEGER NOT NULL,
            id_etudiant INTEGER NOT NULL,
            valeur REAL NOT NULL CHECK(valeur >= 0 AND valeur <= 20),
            observation TEXT,
            date_saisie TEXT NOT NULL,
            FOREIGN KEY (id_evaluation) REFERENCES Evaluation(id_evaluation) ON DELETE CASCADE,
            FOREIGN KEY (id_etudiant) REFERENCES Etudiant(id_etudiant),
            UNIQUE(id_evaluation, id_etudiant)
        );

        -- 14. Bulletin
        CREATE TABLE IF NOT EXISTS Bulletin (
            id_bulletin INTEGER PRIMARY KEY AUTOINCREMENT,
            id_etudiant INTEGER NOT NULL,
            id_classe INTEGER NOT NULL,
            id_annee INTEGER NOT NULL,
            periode TEXT NOT NULL DEFAULT 'Semestre 1',
            moyenne_generale REAL NOT NULL,
            rang INTEGER NOT NULL,
            total_etudiants INTEGER NOT NULL,
            taux_assiduite REAL NOT NULL,
            absences_nj INTEGER NOT NULL DEFAULT 0,
            mention TEXT NOT NULL,
            appreciation TEXT,
            publie INTEGER NOT NULL DEFAULT 0,
            date_publication TEXT,
            FOREIGN KEY (id_etudiant) REFERENCES Etudiant(id_etudiant),
            FOREIGN KEY (id_classe) REFERENCES Classe(id_classe),
            FOREIGN KEY (id_annee) REFERENCES AnneeAcademique(id_annee),
            UNIQUE(id_etudiant, id_annee, periode)
        );

        -- 15. Notification
        CREATE TABLE IF NOT EXISTS Notification (
            id_notification INTEGER PRIMARY KEY AUTOINCREMENT,
            id_parent INTEGER NOT NULL,
            id_etudiant INTEGER,
            type_notif TEXT NOT NULL,
            titre TEXT NOT NULL,
            message TEXT NOT NULL,
            canal TEXT NOT NULL DEFAULT 'Application',
            lu INTEGER NOT NULL DEFAULT 0,
            date_creation TEXT NOT NULL,
            FOREIGN KEY (id_parent) REFERENCES Parent(id_parent),
            FOREIGN KEY (id_etudiant) REFERENCES Etudiant(id_etudiant)
        );

        -- 16. PreferenceParent
        CREATE TABLE IF NOT EXISTS PreferenceParent (
            id_pref INTEGER PRIMARY KEY AUTOINCREMENT,
            id_parent INTEGER NOT NULL UNIQUE,
            alerte_absence_sms INTEGER NOT NULL DEFAULT 1,
            alerte_absence_email INTEGER NOT NULL DEFAULT 1,
            alerte_rg6_push INTEGER NOT NULL DEFAULT 1,
            publication_bulletin INTEGER NOT NULL DEFAULT 1,
            FOREIGN KEY (id_parent) REFERENCES Parent(id_parent)
        );

        -- 17. Parametre
        CREATE TABLE IF NOT EXISTS Parametre (
            cle TEXT PRIMARY KEY,
            valeur TEXT NOT NULL,
            description TEXT
        );

        -- 18. Journal
        CREATE TABLE IF NOT EXISTS Journal (
            id_journal INTEGER PRIMARY KEY AUTOINCREMENT,
            id_utilisateur INTEGER,
            utilisateur_nom TEXT NOT NULL,
            action TEXT NOT NULL,
            cible TEXT,
            date_heure TEXT NOT NULL,
            details TEXT,
            FOREIGN KEY (id_utilisateur) REFERENCES Utilisateur(id_utilisateur)
        );

        -- Index de performance (Section 8 du dossier)
        CREATE INDEX IF NOT EXISTS idx_etudiant_matricule ON Etudiant(matricule);
        CREATE INDEX IF NOT EXISTS idx_etudiant_nom ON Etudiant(nom, prenom);
        CREATE INDEX IF NOT EXISTS idx_seance_date_classe ON Seance(date_seance, id_classe);
        CREATE INDEX IF NOT EXISTS idx_presence_seance_etudiant ON Presence(id_seance, id_etudiant);
        CREATE INDEX IF NOT EXISTS idx_notif_parent_lu ON Notification(id_parent, lu);
        """
    )
    conn.commit()


def inserer_donnees_demo(conn):
    """Peuple la base avec les données réalistes USAT pour tests et soutenance."""
    cur = conn.cursor()
    if cur.execute("SELECT COUNT(*) FROM Utilisateur").fetchone()[0] > 0:
        return

    aujourd_hui = date.today()
    # Garantir des dates passées dans le mois courant pour le test RG6
    j_moins_4 = (aujourd_hui - timedelta(days=4)).isoformat() if aujourd_hui.day > 4 else aujourd_hui.replace(day=1).isoformat()
    j_moins_2 = (aujourd_hui - timedelta(days=2)).isoformat() if aujourd_hui.day > 2 else aujourd_hui.replace(day=1).isoformat()
    j_aujourdhui = aujourd_hui.isoformat()
    j_demain = (aujourd_hui + timedelta(days=1)).isoformat()

    # Paramètres par défaut (RG4, RG6, RG10)
    cur.executemany(
        "INSERT INTO Parametre (cle, valeur, description) VALUES (?, ?, ?)",
        [
            ("seuil_retard", "30", "Minutes au-delà desquelles un retard compte comme absence (RG4)"),
            ("seuil_alerte", "3", "Nombre d'absences non justifiées/mois déclenchant l'alerte (RG6)"),
            ("delai_justificatif", "7", "Délai maximal en jours pour déposer un justificatif (RG10)"),
            ("etablissement", "Université Internationale des Sciences Agricoles et Technologies (USAT)", "Nom officiel"),
        ],
    )

    # Année académique
    cur.execute(
        "INSERT INTO AnneeAcademique (libelle, date_debut, date_fin, en_cours) VALUES (?, ?, ?, ?)",
        ("2026-2027", "2026-09-15", "2027-07-15", 1),
    )
    id_annee = cur.lastrowid

    # Filières & Classes
    cur.execute("INSERT INTO Filiere (code, libelle) VALUES ('INFO', 'Technologies & Informatique')")
    id_fil_info = cur.lastrowid
    cur.execute("INSERT INTO Filiere (code, libelle) VALUES ('AGRO', 'Sciences Agricoles')")
    id_fil_agro = cur.lastrowid

    cur.execute(
        "INSERT INTO Classe (nom_classe, id_filiere, niveau, id_annee) VALUES (?, ?, ?, ?)",
        ("L2 Informatique", id_fil_info, "Licence 2", id_annee),
    )
    id_classe_l2 = cur.lastrowid
    cur.execute(
        "INSERT INTO Classe (nom_classe, id_filiere, niveau, id_annee) VALUES (?, ?, ?, ?)",
        ("L1 Agronomie", id_fil_agro, "Licence 1", id_annee),
    )
    id_classe_l1 = cur.lastrowid

    # Matières
    cur.executemany(
        "INSERT INTO Matiere (code_matiere, libelle_matiere, coefficient) VALUES (?, ?, ?)",
        [
            ("INF201", "Base de données", 3.0),
            ("INF202", "Développement Web Python", 3.0),
            ("AGR101", "Agronomie Générale", 2.0),
        ],
    )
    id_mat_bd = cur.execute("SELECT id_matiere FROM Matiere WHERE code_matiere='INF201'").fetchone()[0]
    id_mat_py = cur.execute("SELECT id_matiere FROM Matiere WHERE code_matiere='INF202'").fetchone()[0]
    id_mat_ag = cur.execute("SELECT id_matiere FROM Matiere WHERE code_matiere='AGR101'").fetchone()[0]

    # Utilisateurs (mot de passe de démo = 1234 haché)
    mdp_hash = generate_password_hash("1234")
    utilisateurs = [
        ("admin", mdp_hash, "Administrateur USAT", "Administrateur"),
        ("secretariat", mdp_hash, "Mme Traoré (Secrétariat)", "Secretariat"),
        ("direction", mdp_hash, "Directeur Général USAT", "Direction"),
        ("prof.diallo", mdp_hash, "Dr. Diallo Moussa", "Enseignant"),
        ("prof.kouame", mdp_hash, "Pr. Kouamé Aya", "Enseignant"),
        ("parent.kone", mdp_hash, "M. KONE Seydou", "Parent"),
        ("parent.dupont", mdp_hash, "Mme DUPONT Claire", "Parent"),
        ("parent.martin", mdp_hash, "M. MARTIN Luc", "Parent"),
        ("parent.sow", mdp_hash, "Mme SOW Fatou", "Parent"),
    ]
    cur.executemany(
        "INSERT INTO Utilisateur (identifiant, mot_de_passe_hache, nom_complet, role) VALUES (?, ?, ?, ?)",
        utilisateurs,
    )

    def get_uid(ident):
        return cur.execute("SELECT id_utilisateur FROM Utilisateur WHERE identifiant=?", (ident,)).fetchone()[0]

    # Enseignants
    cur.execute(
        "INSERT INTO Enseignant (nom, prenom, specialite, contact, email, id_utilisateur) VALUES (?, ?, ?, ?, ?, ?)",
        ("DIALLO", "Moussa", "Bases de données & SI", "+225 07 10 20 30 01", "diallo@usat.edu", get_uid("prof.diallo")),
    )
    id_prof_diallo = cur.lastrowid

    cur.execute(
        "INSERT INTO Enseignant (nom, prenom, specialite, contact, email, id_utilisateur) VALUES (?, ?, ?, ?, ?, ?)",
        ("KOUAMÉ", "Aya", "Agronomie & Biotechnologies", "+225 07 10 20 30 02", "kouame@usat.edu", get_uid("prof.kouame")),
    )
    id_prof_kouame = cur.lastrowid

    # Parents + Préférences
    parents_data = [
        ("KONE", "Seydou", "+225 05 44 11 22 01", "seydou.kone@mail.ci", get_uid("parent.kone")),
        ("DUPONT", "Claire", "+225 05 44 11 22 02", "claire.dupont@mail.ci", get_uid("parent.dupont")),
        ("MARTIN", "Luc", "+225 05 44 11 22 03", "luc.martin@mail.ci", get_uid("parent.martin")),
        ("SOW", "Fatou", "+225 05 44 11 22 04", "fatou.sow@mail.ci", get_uid("parent.sow")),
    ]
    parent_ids = {}
    for nom, prenom, tel, email, uid in parents_data:
        cur.execute(
            "INSERT INTO Parent (nom, prenom, telephone, email, id_utilisateur) VALUES (?, ?, ?, ?, ?)",
            (nom, prenom, tel, email, uid),
        )
        pid = cur.lastrowid
        parent_ids[nom] = pid
        cur.execute("INSERT INTO PreferenceParent (id_parent) VALUES (?)", (pid,))

    # Étudiants (L2 Informatique + L1 Agronomie)
    etudiants_l2 = [
        ("E2026-001", "DUPONT", "Marie", "2005-03-14", "+225 01 00 00 01", parent_ids["DUPONT"], "#111642"),
        ("E2026-002", "KONE", "Ibrahim", "2004-11-22", "+225 01 00 00 02", parent_ids["KONE"], "#0DA63A"),
        ("E2026-003", "MARTIN", "Paul", "2005-07-08", "+225 01 00 00 03", parent_ids["MARTIN"], "#1E3A8A"),
        ("E2026-004", "SOW", "Aminata", "2005-01-19", "+225 01 00 00 04", parent_ids["SOW"], "#0F766E"),
        ("E2026-005", "BAMBA", "Youssouf", "2004-09-02", "+225 01 00 00 05", parent_ids["KONE"], "#334155"),
        ("E2026-006", "N'GUESSAN", "Grace", "2005-06-30", "+225 01 00 00 06", parent_ids["SOW"], "#111642"),
    ]
    etu_ids = {}
    for mat, nom, prenom, ddn, contact, pid, col in etudiants_l2:
        svg = generer_portrait_svg(nom, prenom, col)
        cur.execute(
            """INSERT INTO Etudiant (matricule, nom, prenom, date_naissance, contact, id_parent, photo, id_classe, actif)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, 1)""",
            (mat, nom, prenom, ddn, contact, pid, svg, id_classe_l2),
        )
        etu_ids[mat] = cur.lastrowid

    # 2 étudiants en L1 Agronomie
    for mat, nom, prenom, ddn in [
        ("E2026-101", "COULIBALY", "Mariam", "2006-02-11"),
        ("E2026-102", "YAO", "Kevin", "2005-12-05"),
    ]:
        svg = generer_portrait_svg(nom, prenom, "#0DA63A")
        cur.execute(
            """INSERT INTO Etudiant (matricule, nom, prenom, date_naissance, contact, id_parent, photo, id_classe, actif)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, 1)""",
            (mat, nom, prenom, ddn, "+225 01 99 00 00", parent_ids["DUPONT"], svg, id_classe_l1),
        )

    # Séances passées validées (pour donner 2 absences non justifiées ce mois-ci à KONE Ibrahim)
    cur.execute(
        """INSERT INTO Seance (id_classe, id_matiere, id_enseignant, date_seance, heure_debut, heure_fin, salle, statut, valide, date_validation)
           VALUES (?, ?, ?, ?, '08:00', '10:00', 'Labo Info 1', 'Validee', 1, ?)""",
        (id_classe_l2, id_mat_bd, id_prof_diallo, j_moins_4, j_moins_4),
    )
    id_s1 = cur.lastrowid

    cur.execute(
        """INSERT INTO Seance (id_classe, id_matiere, id_enseignant, date_seance, heure_debut, heure_fin, salle, statut, valide, date_validation)
           VALUES (?, ?, ?, ?, '10:15', '12:15', 'Labo Info 2', 'Validee', 1, ?)""",
        (id_classe_l2, id_mat_py, id_prof_diallo, j_moins_2, j_moins_2),
    )
    id_s2 = cur.lastrowid

    # Présences passées : KONE Ibrahim absent aux 2 séances (donc 2 absences NJ avant la séance du jour)
    for sid in (id_s1, id_s2):
        for mat, eid in etu_ids.items():
            statut = "Absent" if mat == "E2026-002" else "Présent"
            abs_rg4 = 1 if statut == "Absent" else 0
            cur.execute(
                """INSERT INTO Presence (id_seance, id_etudiant, statut, minutes_retard, compte_absent_rg4, date_saisie)
                   VALUES (?, ?, ?, 0, ?, ?)""",
                (sid, eid, statut, abs_rg4, j_moins_2),
            )

    # Séance d'aujourd'hui (prête pour l'appel du test Étape 5 !)
    cur.execute(
        """INSERT INTO Seance (id_classe, id_matiere, id_enseignant, date_seance, heure_debut, heure_fin, salle, statut, valide)
           VALUES (?, ?, ?, ?, '08:00', '10:00', 'Amphi USAT', 'Planifiee', 0)""",
        (id_classe_l2, id_mat_bd, id_prof_diallo, j_aujourdhui),
    )
    # Séance de demain + séance L1 Agronomie
    cur.execute(
        """INSERT INTO Seance (id_classe, id_matiere, id_enseignant, date_seance, heure_debut, heure_fin, salle, statut, valide)
           VALUES (?, ?, ?, ?, '14:00', '16:00', 'Labo Info 1', 'Planifiee', 0)""",
        (id_classe_l2, id_mat_py, id_prof_diallo, j_demain),
    )
    cur.execute(
        """INSERT INTO Seance (id_classe, id_matiere, id_enseignant, date_seance, heure_debut, heure_fin, salle, statut, valide)
           VALUES (?, ?, ?, ?, '08:00', '10:00', 'Salle Agro 2', 'Planifiee', 0)""",
        (id_classe_l1, id_mat_ag, id_prof_kouame, j_aujourdhui),
    )

    # Évaluations & Notes (pour que Notes & Bulletins soient directement testables)
    cur.execute(
        """INSERT INTO Evaluation (id_classe, id_matiere, id_enseignant, titre, type_eval, coefficient, date_eval, periode)
           VALUES (?, ?, ?, 'Devoir SQL & Modélisation', 'Devoir', 1.0, ?, 'Semestre 1')""",
        (id_classe_l2, id_mat_bd, id_prof_diallo, j_moins_4),
    )
    id_ev1 = cur.lastrowid

    cur.execute(
        """INSERT INTO Evaluation (id_classe, id_matiere, id_enseignant, titre, type_eval, coefficient, date_eval, periode)
           VALUES (?, ?, ?, 'TP Flask & API', 'TP', 1.0, ?, 'Semestre 1')""",
        (id_classe_l2, id_mat_py, id_prof_diallo, j_moins_2),
    )
    id_ev2 = cur.lastrowid

    notes_demo = [
        ("E2026-001", 16.5, 17.0, "Excellent travail"),
        ("E2026-002", 11.5, 10.5, "Doit surveiller son assiduité"),
        ("E2026-003", 14.0, 13.5, "Bon niveau"),
        ("E2026-004", 15.5, 16.0, "Très sérieuse"),
        ("E2026-005", 12.0, 12.5, "Peut mieux faire"),
        ("E2026-006", 13.5, 14.0, "En progrès"),
    ]
    for mat, n1, n2, obs in notes_demo:
        eid = etu_ids[mat]
        cur.execute(
            "INSERT INTO Note (id_evaluation, id_etudiant, valeur, observation, date_saisie) VALUES (?, ?, ?, ?, ?)",
            (id_ev1, eid, n1, obs, j_moins_4),
        )
        cur.execute(
            "INSERT INTO Note (id_evaluation, id_etudiant, valeur, observation, date_saisie) VALUES (?, ?, ?, ?, ?)",
            (id_ev2, eid, n2, obs, j_moins_2),
        )

    # Journal initial
    cur.execute(
        """INSERT INTO Journal (id_utilisateur, utilisateur_nom, action, cible, date_heure, details)
           VALUES (?, 'Système USAT', 'INITIALISATION', 'Base SQLite', ?, 'Création des 18 tables et données de démonstration')""",
        (get_uid("admin"), f"{j_aujourdhui} 07:30:00"),
    )

    conn.commit()


def initialiser_base(forcer_reset=False):
    """Initialise ou réinitialise complètement la base ecole.db."""
    if forcer_reset and os.path.exists(DB_PATH):
        os.remove(DB_PATH)
    conn = get_connection()
    try:
        creer_tables(conn)
        inserer_donnees_demo(conn)
    finally:
        conn.close()


if __name__ == "__main__":
    initialiser_base(forcer_reset=False)
    print("✅ Base SQLite USAT prête :", DB_PATH)
