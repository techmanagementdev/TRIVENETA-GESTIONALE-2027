"""
Psychometric questionnaire scoring service
Implements scoring algorithms for various psychometric instruments
"""

import json
from typing import Dict, List, Any, Optional
from decimal import Decimal

# Domain mappings for aggregating facets into broader domains
DOMAIN_MAPPINGS = {
    'Cacioppo1982': {
        'Need for Cognition': 'Cognitive Engagement',
        'Cognitive Reflection': 'Cognitive Engagement',
        'Preference for Consistency': 'Cognitive Style'
    },
    'IPIP-IPC': {
        'Dominance': 'Agency',
        'Disparagement': 'Agency',
        'Gregariousness': 'Agency',
        'Warmth': 'Communion',
        'Tolerance': 'Communion',
        'Introversion': 'Low Agency',
        'Submissiveness': 'Low Agency',
        'Callousness': 'Low Communion'
    },
    'Levenson1981': {
        'Internality': 'Internal Locus of Control',
        'Powerful Others': 'External Locus of Control',
        'Chance': 'External Locus of Control'
    },
    'BIS_BAS': {
        'BIS': 'Behavioral Inhibition',
        'BAS Drive': 'Behavioral Activation',
        'BAS Fun Seeking': 'Behavioral Activation',
        'BAS Reward Responsiveness': 'Behavioral Activation'
    },
    'Engagement': {
        'Partecipazione Attiva': 'Engagement',
        'Proattività': 'Engagement',
        'Attenzione': 'Engagement',
        'Impegno': 'Engagement'
    },
    'Leadership': {
        'Visione': 'Leadership Effectiveness',
        'Decisione': 'Leadership Effectiveness',
        'Empowerment': 'Leadership Effectiveness',
        'Comunicazione': 'Leadership Effectiveness'
    },
    'Influence': {
        'Comunicazione Persuasiva': 'Influence Capacity',
        'Rete Relazionale': 'Influence Capacity',
        'Credibilità': 'Influence Capacity',
        'Autorità': 'Influence Capacity'
    },
    'Enneagram': {
        'Tipo 1 – Riformatore': 'Istinto (Gut)',
        'Tipo 2 – Aiutante': 'Cuore (Heart)',
        'Tipo 3 – Realizzatore': 'Cuore (Heart)',
        'Tipo 4 – Individualista': 'Cuore (Heart)',
        'Tipo 5 – Investigatore': 'Testa (Head)',
        'Tipo 6 – Leale': 'Testa (Head)',
        'Tipo 7 – Entusiasta': 'Testa (Head)',
        'Tipo 8 – Leader': 'Istinto (Gut)',
        'Tipo 9 – Pacificatore': 'Istinto (Gut)'
    }
}

# Domain narratives for profile generation
DOMAIN_NARRATIVES = {
    'Cognitive Engagement': 'enjoyment of effortful thinking and complex problem solving.',
    'Cognitive Style': 'preference for stable, consistent thinking patterns.',
    'Internal Locus of Control': 'a belief that outcomes depend mainly on one\'s own actions.',
    'External Locus of Control': 'a belief that outcomes are mainly due to chance, fate, or powerful others.',
    'Behavioral Inhibition': 'cautiousness, sensitivity to potential punishment, and avoidance focus.',
    'Behavioral Activation': 'reward focus, approach motivation, and readiness to pursue goals.',
    'Agency': 'assertive, leading, and influence-focused interpersonal behavior.',
    'Low Agency': 'more reserved, deferential, or cautious interpersonal stance.',
    'Communion': 'warmth, closeness, and affiliation in relationships.',
    'Low Communion': 'greater interpersonal distance and focus on autonomy over closeness.'
    ,
    'Engagement': 'active participation, initiative, sustained attention, and dependable follow-through.',
    'Leadership Effectiveness': 'clarity of vision, timely decision-making, empowering others, and clear communication.',
    'Influence Capacity': 'persuasive communication, trusted credibility, network leverage, and calm authority.'
    ,
    'Istinto (Gut)': 'energia istintiva, azione diretta, attenzione a controllo e stabilità.',
    'Cuore (Heart)': 'focus su relazioni, identità, autenticità ed empatia.',
    'Testa (Head)': 'orientamento ad analisi, pianificazione, sicurezza e possibilità.'
}

# Facet descriptions for detailed profiles
FACET_DESCRIPTIONS = {
    'Cacioppo1982': {
        'Need for Cognition': {
            'short': 'Enjoys thinking deeply, solving complex problems, and engaging in intellectual challenges.',
            'comm': 'Use intellectual, thought-provoking communication, encourage debate.',
            'strategy': 'Excels in analytical, research, or strategic roles.',
            'persuasion': 'Motivated by complexity, reasoning, and evidence.',
            'conflict': 'Prefers logical, rational resolution, avoids emotional appeals.',
            'markers': 'Thoughtful, analytical, values learning.'
        }
    },
    'IPIP-IPC': {
        'Dominance': {
            'short': 'Assertive, controlling, comfortable with authority, and willing to take charge.',
            'comm': 'Use direct, clear communication, clarify roles, and encourage leadership.',
            'strategy': 'Ideal for leadership, negotiation, or decision-making roles.',
            'persuasion': 'Motivated by authority, clear outcomes, and opportunities to influence.',
            'conflict': 'Sets firm boundaries, expects accountability, and prefers direct resolution.',
            'markers': 'Dominant, decisive, comfortable with responsibility.'
        },
        'Warmth': {
            'short': 'Friendly, warm, values harmony and collaboration.',
            'comm': 'Use empathetic, supportive language, foster connection.',
            'strategy': 'Ideal for team roles, customer service, or relationship-focused tasks.',
            'persuasion': 'Motivated by connection, empathy, and shared goals.',
            'conflict': 'Seeks harmonious solutions, prioritizes relationship repair.',
            'markers': 'Warm, approachable, mediates group dynamics.'
        }
    },
    'Levenson1981': {
        'Internality': {
            'short': 'Belief that outcomes are determined by one\'s own actions and abilities.',
            'comm': 'Support self-efficacy, encourage personal growth and responsibility.',
            'strategy': 'Fits independent, leadership, or entrepreneurial roles.',
            'persuasion': 'Motivated by achievement, self-improvement, and recognition.',
            'conflict': 'Prefers direct, self-responsible resolution.',
            'markers': 'Internal locus, confident, values independence.'
        },
        'Powerful Others': {
            'short': 'Belief that outcomes are controlled by powerful others or external circumstances.',
            'comm': 'Reference authority, provide expert endorsement, clarify hierarchy.',
            'strategy': 'Fits structured, hierarchical, or team roles.',
            'persuasion': 'Motivated by expert guidance and clear leadership.',
            'conflict': 'Prefers authority mediation, avoids solo decision-making.',
            'markers': 'External locus, compliant, values guidance.'
        },
        'Chance': {
            'short': 'Belief that luck, fate, or randomness determines life events.',
            'comm': 'Use low-control framing, highlight opportunities, avoid rigid plans.',
            'strategy': 'Excels in flexible, creative, or exploratory roles.',
            'persuasion': 'Motivated by opportunity, novelty, and serendipity.',
            'conflict': 'Prefers acceptance, avoids blame.',
            'markers': 'Chance-oriented, adaptable, values spontaneity.'
        }
    },
    'BIS_BAS': {
        'BIS': {
            'short': 'Sensitive to punishment, risk, and negative outcomes. Avoids danger and stressful situations.',
            'comm': 'Use risk-aware, reassuring communication, outline safety measures.',
            'strategy': 'Best in safe, predictable environments.',
            'persuasion': 'Motivated by risk minimization and security.',
            'conflict': 'Needs gentle handling, avoids confrontation.',
            'markers': 'Inhibition system, risk-averse, prefers certainty.'
        },
        'BAS Drive': {
            'short': 'Motivated by achievement, power, and recognition. Pushes self to succeed and take charge.',
            'comm': 'Use purposeful, goal-oriented communication, set clear milestones.',
            'strategy': 'Excels in achievement, leadership, and competitive roles.',
            'persuasion': 'Motivated by goal clarity, rewards, and recognition.',
            'conflict': 'Prefers results-focused resolution.',
            'markers': 'Driven, ambitious, values progress.'
        },
        'BAS Fun Seeking': {
            'short': 'Seeks pleasure, novelty, and excitement. Enjoys variety, spontaneity, and energetic environments.',
            'comm': 'Use fun, engaging communication, encourage exploration.',
            'strategy': 'Thrives in dynamic, creative, or entertainment roles.',
            'persuasion': 'Motivated by enjoyment, novelty, and positive feedback.',
            'conflict': 'Prefers light, playful resolution.',
            'markers': 'Fun-seeking, energetic, values excitement.'
        },
        'BAS Reward Responsiveness': {
            'short': 'Responsive to rewards and positive outcomes, motivated by achievement and recognition.',
            'comm': 'Use positive reinforcement, highlight benefits and rewards.',
            'strategy': 'Best in reward-driven, achievement-focused roles.',
            'persuasion': 'Motivated by visible rewards and positive outcomes.',
            'conflict': 'Prefers win-win solutions with clear benefits.',
            'markers': 'Reward-responsive, achievement-oriented, values recognition.'
        }
    }
}

def normalize_key(key: str) -> str:
    """Normalize key for matching (lowercase, alphanumeric only)"""
    return ''.join(c.lower() for c in key if c.isalnum())

def compute_domain_scores(instrument: str, category_averages: Dict[str, float]) -> Dict[str, float]:
    """Compute domain scores from category averages"""
    if not category_averages:
        return {}
    
    instr_map = DOMAIN_MAPPINGS.get(instrument, {})
    domain_buckets = {}
    
    for cat, avg in category_averages.items():
        norm_cat = normalize_key(cat)
        domain = None
        
        for map_key, map_domain in instr_map.items():
            if normalize_key(map_key) in norm_cat or norm_cat in normalize_key(map_key):
                domain = map_domain
                break
        
        if domain:
            if domain not in domain_buckets:
                domain_buckets[domain] = []
            domain_buckets[domain].append(avg)
    
    domain_averages = {}
    for domain, values in domain_buckets.items():
        if values:
            domain_averages[domain] = sum(values) / len(values)
    
    return domain_averages

def normalize_likert(value: Any, reverse: bool = False, scale_min: int = 1, scale_max: int = 5) -> Optional[float]:
    """Normalize Likert scale response to -1 to +1 range"""
    try:
        v = float(value)
        if v < scale_min or v > scale_max:
            return None
        # Normalize: (value - midpoint) / half_range
        norm = (v - (scale_min + scale_max) / 2) / ((scale_max - scale_min) / 2)
        if reverse:
            norm = -norm
        return norm
    except (ValueError, TypeError):
        return None

def score_questionnaire(
    instrument_type: str,
    questions: List[Dict[str, Any]],
    responses: Dict[str, Any],
    scale_min: int = 1,
    scale_max: int = 5
) -> Dict[str, Any]:
    """
    Score a questionnaire response
    
    Args:
        instrument_type: Type of instrument (Cacioppo1982, IPIP-IPC, Levenson1981, BIS_BAS)
        questions: List of question objects with category, reverse, formula
        responses: Dictionary mapping question text/ID to response value
        scale_min: Minimum scale value (default 1)
        scale_max: Maximum scale value (default 5)
    
    Returns:
        Dictionary with category_averages, domain_scores, dominant_category, profile_summary
    """
    # Group responses by category
    category_buckets = {}
    
    for q in questions:
        q_text = q.get('question', '')
        q_category = q.get('category', 'Default')
        q_reverse = q.get('reverse', False)
        q_formula = q.get('formula', None)
        
        # Find response for this question
        response_value = None
        for resp_key, resp_val in responses.items():
            if normalize_key(str(resp_key)) == normalize_key(q_text) or q_text in str(resp_key):
                response_value = resp_val
                break
        
        if response_value is None:
            continue
        
        # Special handling for IPIP-IPC (binary scoring)
        if instrument_type == 'IPIP-IPC':
            try:
                num_val = float(response_value)
                binary = 1 if num_val > 0 else 0
                if q_reverse:
                    binary = 1 - binary
                score = binary
            except (ValueError, TypeError):
                continue
        else:
            # Standard Likert normalization
            score = normalize_likert(response_value, q_reverse, scale_min, scale_max)
            if score is None:
                continue
            
            # Apply formula weight if available
            if q_formula is not None:
                try:
                    formula_val = float(q_formula)
                    score = score * abs(formula_val)
                except (ValueError, TypeError):
                    pass
        
        if q_category not in category_buckets:
            category_buckets[q_category] = []
        category_buckets[q_category].append(score)
    
    # Calculate category averages
    category_averages = {}
    for cat, scores in category_buckets.items():
        if scores:
            category_averages[cat] = sum(scores) / len(scores)
    
    # Compute domain scores
    domain_scores = compute_domain_scores(instrument_type, category_averages)
    
    # Find dominant category
    dominant_category = 'Undetermined'
    max_avg = float('-inf')
    for cat, avg in category_averages.items():
        if avg > max_avg:
            max_avg = avg
            dominant_category = cat
    
    # Generate profile summary
    profile_summary = generate_profile_summary(
        instrument_type,
        dominant_category,
        category_averages,
        domain_scores
    )
    
    return {
        'category_averages': category_averages,
        'domain_scores': domain_scores,
        'dominant_category': dominant_category,
        'profile_summary': profile_summary
    }

def generate_profile_summary(
    instrument: str,
    dominant_category: str,
    category_averages: Dict[str, float],
    domain_scores: Dict[str, float]
) -> str:
    """Generate human-readable profile summary"""
    instrument_texts = {
        'Cacioppo1982': 'Need for Cognition measures enjoyment of effortful cognitive activity and thinking style.',
        'IPIP-IPC': 'The Interpersonal Circumplex locates interpersonal style along Agency (dominance) and Communion (warmth) axes.',
        'Levenson1981': 'Locus of Control scales indicate whether a person tends to see outcomes as driven by their own actions or external forces.',
        'BIS_BAS': 'BIS/BAS scales describe avoidance and approach motivation in response to punishment and reward signals.',
        'Engagement': 'Il questionario di Engagement misura partecipazione, proattività, attenzione e impegno durante e dopo le riunioni.',
        'Leadership': 'La Leadership efficace combina visione, decisione, empowerment e comunicazione per guidare team e iniziative.',
        'Influence': 'L\'Indice di Influenza valuta la capacità di persuadere, attivare reti, mantenere credibilità ed esercitare autorità.',
        'Enneagram': 'L\'Enneagramma descrive nove motivazioni e strategie predominanti, raggruppate nei centri di Testa, Cuore e Istinto.'
    }
    
    inst_text = instrument_texts.get(instrument, 'This instrument measures personality-relevant dimensions.')
    
    # Find dominant domain
    dominant_domain = 'Undetermined'
    max_dom_score = float('-inf')
    for domain, score in domain_scores.items():
        if score > max_dom_score:
            max_dom_score = score
            dominant_domain = domain
    
    # Build domain text
    domain_text = ''
    if dominant_domain != 'Undetermined':
        base = DOMAIN_NARRATIVES.get(dominant_domain, f'a pronounced tendency related to {dominant_domain.lower()}.')
        domain_text = f'At the broad domain level, the responses suggest relatively stronger {dominant_domain}, indicating {base}'
    elif domain_scores:
        domain_text = 'No single broad domain clearly dominates; scores appear relatively balanced across the mapped domains.'
    else:
        domain_text = 'Domain-level tendencies cannot be summarized because this form\'s categories are not mapped to higher-order domains.'
    
    # Get category description
    cat_description = build_category_description(dominant_category, instrument, category_averages.get(dominant_category))
    
    # Build tendencies text
    sorted_domains = sorted(domain_scores.items(), key=lambda x: x[1], reverse=True)
    tendencies = ', '.join([f'{dom} (avg ≈ {round(score, 2)})' for dom, score in sorted_domains[:3]])
    tendencies_text = f'Across domains, the most pronounced tendencies are: {tendencies}.' if tendencies else ''
    
    return '\n\n'.join([
        inst_text,
        domain_text,
        tendencies_text,
        f'Dominant category (facet) in this response set: {dominant_category}.',
        cat_description
    ])

def build_category_description(category_name: str, instrument_name: str, avg_score: Optional[float]) -> str:
    """Build detailed category description"""
    if not category_name or category_name == 'Undetermined':
        return 'No dominant category reliably identified.'
    
    # Check facet descriptions
    instr_facets = FACET_DESCRIPTIONS.get(instrument_name, {})
    facet_desc = instr_facets.get(category_name)
    
    if facet_desc:
        score_text = f' (score ≈ {round(avg_score, 2)})' if avg_score is not None else ''
        return '\n'.join([
            'Facet summary:',
            facet_desc['short'],
            '',
            'Communication:',
            facet_desc['comm'],
            '',
            'Strategy & Business:',
            facet_desc['strategy'],
            '',
            'Persuasion:',
            facet_desc['persuasion'],
            '',
            'Conflict Resolution:',
            facet_desc['conflict'],
            '',
            'Behavioral Markers:',
            facet_desc['markers'] + score_text
        ])
    
    # Fallback to domain narrative
    domain_map = DOMAIN_MAPPINGS.get(instrument_name, {})
    for map_key, domain in domain_map.items():
        if normalize_key(map_key) == normalize_key(category_name):
            narrative = DOMAIN_NARRATIVES.get(domain, '')
            if narrative:
                return f'Domain summary: {narrative}'
            break
    
    return 'Specific guidance unavailable. General profile suggests focus on this trait\'s natural tendencies.'












