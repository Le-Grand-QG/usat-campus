from datetime import date, datetime


def get_parametre_int(conn, cle, defaut):
    row = conn.execute("SELECT valeur FROM Parametre WHERE cle = ?", (cle,)).fetchone()
    try:
        return int(row["valeur"]) if row else defaut
    except (TypeError, ValueError):
        return defaut


def duree_en_heures(heure_debut, heure_fin):
    """Calcule la durée d'une séance en heures décimales (ex: 08:00 -> 10:00 = 2.0h)."""
    try:
        t1 = datetime.strptime(heure_debut, "%H:%M")
        t2 = datetime.strptime(heure_fin, "%H:%M")
        diff = (t2 - t1).total_seconds() / 3600.0
        return round(max(diff, 0.0), 2)
    except Exception:
        return 2.0


def est_retard_compte_absent(minutes_retard, seuil_retard):
    """RG4 : un retard strictement supérieur au seuil (défaut 30 min) est compté comme absence."""
    return int(minutes_retard or 0) > int(seuil_retard)


def verifier_delai_justificatif_rg10(date_seance_str, date_depot_str, delai_jours):
    """RG10 : retourne True si le dépôt dépasse le délai paramétrable après l'absence."""
    try:
        d_seance = date.fromisoformat(date_seance_str[:10])
        d_depot = date.fromisoformat(date_depot_str[:10])
        return (d_depot - d_seance).days > int(delai_jours)
    except Exception:
        return False


def verifier_conflit_seance_rg12(conn, date_seance, heure_debut, heure_fin, id_classe, id_enseignant, exclude_id=None):
    """
    RG12 : vérifie qu'il n'y a ni chevauchement pour la classe, ni chevauchement pour l'enseignant
    à la même date (hors séances annulées RG11).
    Retourne None si OK, sinon un message explicite.
    """
    if heure_debut >= heure_fin:
        return "L'heure de fin doit être postérieure à l'heure de début."

    query = """
        SELECT s.id_seance, s.heure_debut, s.heure_fin, s.id_classe, s.id_enseignant,
               c.nom_classe, e.nom || ' ' || e.prenom AS nom_prof
        FROM Seance s
        JOIN Classe c ON c.id_classe = s.id_classe
        JOIN Enseignant e ON e.id_enseignant = s.id_enseignant
        WHERE s.date_seance = ?
          AND s.statut != 'Annulee'
          AND (s.heure_debut < ? AND ? < s.heure_fin)
    """
    params = [date_seance, heure_fin, heure_debut]
    if exclude_id:
        query += " AND s.id_seance != ?"
        params.append(exclude_id)

    conflits = conn.execute(query, params).fetchall()
    for c in conflits:
        if int(c["id_classe"]) == int(id_classe):
            return (
                f"Conflit RG12 : la classe {c['nom_classe']} a déjà une séance "
                f"de {c['heure_debut']} à {c['heure_fin']} le {date_seance}."
            )
        if int(c["id_enseignant"]) == int(id_enseignant):
            return (
                f"Conflit RG12 : l'enseignant {c['nom_prof']} est déjà occupé "
                f"de {c['heure_debut']} à {c['heure_fin']} le {date_seance}."
            )
    return None


def calculer_assiduite_etudiant(conn, id_etudiant, date_debut=None, date_fin=None):
    """
    Calcule les indicateurs officiels d'un étudiant :
    - RG4 : retards > seuil comptés comme absences
    - RG5 : absences justifiées uniquement si Justificatif.statut_validation == 'Valide'
    - RG11 : les séances 'Annulee' sont exclues des statistiques
    """
    query = """
        SELECT p.id_presence, p.statut, p.minutes_retard, p.compte_absent_rg4,
               s.date_seance, s.heure_debut, s.heure_fin,
               j.statut_validation
        FROM Presence p
        JOIN Seance s ON s.id_seance = p.id_seance
        LEFT JOIN Justificatif j ON j.id_presence = p.id_presence
        WHERE p.id_etudiant = ?
          AND s.statut = 'Validee'
    """
    params = [id_etudiant]
    if date_debut:
        query += " AND s.date_seance >= ?"
        params.append(date_debut)
    if date_fin:
        query += " AND s.date_seance <= ?"
        params.append(date_fin)

    lignes = conn.execute(query, params).fetchall()

    total_seances = len(lignes)
    presents = 0
    retards_simples = 0
    retards_rg4 = 0
    absences_brutes = 0
    absences_justifiees = 0
    heures_perdues = 0.0

    for l in lignes:
        statut = l["statut"]
        rg4 = int(l["compte_absent_rg4"] or 0) == 1
        est_abs = (statut == "Absent") or (statut == "Retard" and rg4)

        if statut == "Présent":
            presents += 1
        elif statut == "Retard" and not rg4:
            retards_simples += 1
        elif statut == "Retard" and rg4:
            retards_rg4 += 1
        elif statut == "Absent":
            absences_brutes += 1

        if est_abs:
            heures_perdues += duree_en_heures(l["heure_debut"], l["heure_fin"])
            if l["statut_validation"] == "Valide":
                absences_justifiees += 1

    absences_totales = absences_brutes + retards_rg4
    absences_non_justifiees = max(0, absences_totales - absences_justifiees)

    # Formule du dossier : (séances présent + séances retard non-RG4) / total séances * 100
    taux_assiduite = (
        round(((presents + retards_simples) / total_seances) * 100.0, 1)
        if total_seances > 0
        else 100.0
    )

    return {
        "total_seances": total_seances,
        "presents": presents,
        "retards_simples": retards_simples,
        "retards_rg4": retards_rg4,
        "absences_brutes": absences_brutes,
        "absences_totales": absences_totales,
        "absences_justifiees": absences_justifiees,
        "absences_non_justifiees": absences_non_justifiees,
        "heures_perdues": round(heures_perdues, 1),
        "taux_assiduite": taux_assiduite,
    }


def absences_nj_mois_courant(conn, id_etudiant, ref_date=None):
    """Compte les absences non justifiées du mois en cours pour le seuil d'alerte RG6."""
    d = ref_date or date.today()
    debut_mois = d.replace(day=1).isoformat()
    fin_mois = d.replace(day=28).isoformat()[:7] + "-31"
    stats = calculer_assiduite_etudiant(conn, id_etudiant, date_debut=debut_mois, date_fin=fin_mois)
    return stats["absences_non_justifiees"]


def calculer_stats_classe(conn, id_classe):
    """Indicateurs globaux d'une classe (taux d'assiduité, absentéisme, effectif actif)."""
    etudiants = conn.execute(
        "SELECT id_etudiant FROM Etudiant WHERE id_classe = ? AND actif = 1",
        (id_classe,),
    ).fetchall()
    if not etudiants:
        return {"effectif": 0, "taux_assiduite": 100.0, "taux_absenteisme": 0.0, "total_absences": 0}

    total_seances_cumule = 0
    total_presents_cumule = 0
    total_absences = 0

    for e in etudiants:
        st = calculer_assiduite_etudiant(conn, e["id_etudiant"])
        total_seances_cumule += st["total_seances"]
        total_presents_cumule += st["presents"] + st["retards_simples"]
        total_absences += st["absences_totales"]

    if total_seances_cumule == 0:
        return {"effectif": len(etudiants), "taux_assiduite": 100.0, "taux_absenteisme": 0.0, "total_absences": 0}

    taux_assid = round((total_presents_cumule / total_seances_cumule) * 100.0, 1)
    taux_abs = round((total_absences / total_seances_cumule) * 100.0, 1)
    return {
        "effectif": len(etudiants),
        "taux_assiduite": taux_assid,
        "taux_absenteisme": taux_abs,
        "total_absences": total_absences,
    }


def calculer_moyenne_etudiant(conn, id_etudiant, periode="Semestre 1"):
    """Calcule la moyenne générale pondérée (/20) et le détail par matière."""
    rows = conn.execute(
        """
        SELECT m.id_matiere, m.code_matiere, m.libelle_matiere, m.coefficient AS coef_matiere,
               ev.titre, ev.type_eval, ev.coefficient AS coef_eval, n.valeur, n.observation
        FROM Note n
        JOIN Evaluation ev ON ev.id_evaluation = n.id_evaluation
        JOIN Matiere m ON m.id_matiere = ev.id_matiere
        WHERE n.id_etudiant = ? AND ev.periode = ?
        ORDER BY m.libelle_matiere, ev.date_eval
        """,
        (id_etudiant, periode),
    ).fetchall()

    if not rows:
        return {"moyenne_generale": 0.0, "matieres": []}

    par_matiere = {}
    for r in rows:
        mid = r["id_matiere"]
        if mid not in par_matiere:
            par_matiere[mid] = {
                "code": r["code_matiere"],
                "libelle": r["libelle_matiere"],
                "coef_matiere": float(r["coef_matiere"]),
                "somme_notes": 0.0,
                "somme_coefs": 0.0,
                "notes": [],
            }
        c_ev = float(r["coef_eval"] or 1.0)
        par_matiere[mid]["somme_notes"] += float(r["valeur"]) * c_ev
        par_matiere[mid]["somme_coefs"] += c_ev
        par_matiere[mid]["notes"].append(dict(r))

    somme_ponderee = 0.0
    total_coefs_mat = 0.0
    details = []
    for m in par_matiere.values():
        moy_mat = round(m["somme_notes"] / m["somme_coefs"], 2) if m["somme_coefs"] > 0 else 0.0
        somme_ponderee += moy_mat * m["coef_matiere"]
        total_coefs_mat += m["coef_matiere"]
        details.append({
            "code": m["code"],
            "libelle": m["libelle"],
            "coefficient": m["coef_matiere"],
            "moyenne": moy_mat,
            "notes": m["notes"],
        })

    moy_gen = round(somme_ponderee / total_coefs_mat, 2) if total_coefs_mat > 0 else 0.0
    return {"moyenne_generale": moy_gen, "matieres": details}


def determiner_mention(moyenne):
    if moyenne >= 16:
        return "Très Bien", "Félicitations du jury USAT. Résultats remarquables."
    if moyenne >= 14:
        return "Bien", "Très bon semestre, poursuivez ainsi."
    if moyenne >= 12:
        return "Assez Bien", "Travail sérieux et satisfaisant."
    if moyenne >= 10:
        return "Passable", "Résultats justes, des efforts supplémentaires sont attendus."
    return "Insuffisant", "Avertissement de travail. Un suivi rapproché est recommandé."


def generer_bulletins_classe(conn, id_classe, periode="Semestre 1", publier=False):
    """Calcule moyennes, rangs et assiduité de toute la classe et enregistre/publie les bulletins."""
    classe = conn.execute("SELECT * FROM Classe WHERE id_classe = ?", (id_classe,)).fetchone()
    if not classe:
        return []

    etudiants = conn.execute(
        "SELECT * FROM Etudiant WHERE id_classe = ? AND actif = 1 ORDER BY nom, prenom",
        (id_classe,),
    ).fetchall()

    resultats = []
    for e in etudiants:
        moy_info = calculer_moyenne_etudiant(conn, e["id_etudiant"], periode)
        assid = calculer_assiduite_etudiant(conn, e["id_etudiant"])
        mention, appreciation = determiner_mention(moy_info["moyenne_generale"])
        resultats.append({
            "etudiant": dict(e),
            "moyenne_generale": moy_info["moyenne_generale"],
            "taux_assiduite": assid["taux_assiduite"],
            "absences_nj": assid["absences_non_justifiees"],
            "mention": mention,
            "appreciation": appreciation,
        })

    # Tri décroissant pour le rang (gestion des ex-aequo)
    resultats.sort(key=lambda x: x["moyenne_generale"], reverse=True)
    total_etudiants = len(resultats)
    rang_courant = 0
    derniere_moy = None
    now_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")

    for idx, item in enumerate(resultats, start=1):
        if item["moyenne_generale"] != derniere_moy:
            rang_courant = idx
            derniere_moy = item["moyenne_generale"]
        item["rang"] = rang_courant

        conn.execute(
            """
            INSERT INTO Bulletin (
                id_etudiant, id_classe, id_annee, periode, moyenne_generale, rang,
                total_etudiants, taux_assiduite, absences_nj, mention, appreciation,
                publie, date_publication
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(id_etudiant, id_annee, periode) DO UPDATE SET
                moyenne_generale = excluded.moyenne_generale,
                rang = excluded.rang,
                total_etudiants = excluded.total_etudiants,
                taux_assiduite = excluded.taux_assiduite,
                absences_nj = excluded.absences_nj,
                mention = excluded.mention,
                appreciation = excluded.appreciation,
                publie = CASE WHEN excluded.publie = 1 THEN 1 ELSE Bulletin.publie END,
                date_publication = CASE WHEN excluded.publie = 1 THEN excluded.date_publication ELSE Bulletin.date_publication END
            """,
            (
                item["etudiant"]["id_etudiant"],
                id_classe,
                classe["id_annee"],
                periode,
                item["moyenne_generale"],
                rang_courant,
                total_etudiants,
                item["taux_assiduite"],
                item["absences_nj"],
                item["mention"],
                item["appreciation"],
                1 if publier else 0,
                now_str if publier else None,
            ),
        )

    conn.commit()
    return resultats
