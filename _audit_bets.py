import sys; sys.path.insert(0,'src')
from predictor import PoissonPredictor
from analyzer import remove_vig_shin
import json

predictor = PoissonPredictor()

print('='*60)
print('  EXISTING BET RE-EVALUATION')
print('='*60)

with open('data/matches.json') as f:
    data = json.load(f)

all_matches = [(m['home'], m['away'], m['date']) for m in data['matches']]
aus_tur = ('Australia', 'Turkiye') in [(h,a) for h,a,d in all_matches] or ('Turkiye', 'Australia') in [(h,a) for h,a,d in all_matches]
print(f'Australia vs Turkiye in schedule: {aus_tur}')
print()

bets = [
    ('Canada', 'BosniaHerzegovina', 'away', 4.90, 75, '2026-06-12'),
    ('England', 'Croatia', 'away', 5.25, 87, '2026-06-18'),
]

for home, away, bet_type, odds, stake, date in bets:
    pred = predictor.predict_match(home, away)
    odds_dict = None
    for m in data['matches']:
        if m['home'] == home and m['away'] == away:
            odds_dict = m['odds']
            break

    if odds_dict:
        implied = remove_vig_shin(odds_dict)
        model_p = pred.prob_away if bet_type == 'away' else pred.prob_home
        edge = model_p * odds - 1

        print(f'--- {home} vs {away} [{date}] ---')
        print(f'  Bet: {bet_type.upper()} @ {odds:.2f}, Stake: {stake}')
        print(f'  ELO: {predictor.get_elo(home):.0f} vs {predictor.get_elo(away):.0f} (diff: {pred.elo_diff:+.0f})')
        print(f'  xG: {pred.expected_goals_home:.2f} - {pred.expected_goals_away:.2f}')
        print(f'  Model 1X2: H={pred.prob_home:.1%} D={pred.prob_draw:.1%} A={pred.prob_away:.1%}')
        print(f'  Market (Shin): H={implied["home"]:.1%} D={implied["draw"]:.1%} A={implied["away"]:.1%}')
        print(f'  Model prob for bet: {model_p:.1%}')
        print(f'  Edge: {edge:+.1%}')
        print(f'  Fair odds: {1/model_p:.2f}')
        print(f'  Most likely score: {pred.most_likely_score()[0]}')
        print(f'  O2.5: {pred.over_under[2.5][0]:.1%} | BTTS: {pred.btts[0]:.1%}')

        b = odds - 1
        p = model_p
        q = 1 - p
        full_kelly = max(0, (b*p - q)/b)
        print(f'  Full Kelly: {full_kelly:.1%}')
        kelly_stake = 2000 * full_kelly * 0.25
        print(f'  Quarter Kelly stake: {kelly_stake:.0f}')

        elo_diff = pred.elo_diff
        elo_win_prob = 1.0 / (1.0 + 10**(-elo_diff/400))
        print(f'  Simple ELO win prob: {elo_win_prob:.1%}')
    else:
        print(f'--- {home} vs {away} --- NOT FOUND in matches.json!')
    print()

# Germany parlay analysis
print('--- Germany -3 x Australia WIN (Parlay) ---')
print('  Germany vs Curacao:')
ger_pred = predictor.predict_match('Germany', 'Curacao')
print(f'    ELO: 1920 vs 1400 (diff: +520)')
print(f'    xG: {ger_pred.expected_goals_home:.2f} - {ger_pred.expected_goals_away:.2f}')
print(f'    Win prob: {ger_pred.prob_home:.1%}')
print(f'    O2.5: {ger_pred.over_under[2.5][0]:.1%}')
# Probability of winning by 4+ (handicap -3)
ah_home, ah_push, ah_away = predictor.asian_handicap_prob('Germany', 'Curacao', -3.0)
print(f'    AH -3.0: Home covers={ah_home:.1%} Push={ah_push:.1%} Away covers={ah_away:.1%}')
print(f'    NOTE: Only {ah_home:.1%} chance Germany wins by 4+ goals')

print('  Australia vs Turkiye: NOT IN SCHEDULE')
aus_pred = predictor.predict_match('Australia', 'Turkiye')
print(f'    ELO: {predictor.get_elo("Australia"):.0f} vs {predictor.get_elo("Turkiye"):.0f} (diff: {aus_pred.elo_diff:+.0f})')
print(f'    xG: {aus_pred.expected_goals_home:.2f} - {aus_pred.expected_goals_away:.2f}')
print(f'    Model 1X2: H={aus_pred.prob_home:.1%} D={aus_pred.prob_draw:.1%} A={aus_pred.prob_away:.1%}')

# Combined probability (independent assumption)
combined = ah_home * aus_pred.prob_home
print(f'  Combined prob (independent): {combined:.1%}')
print(f'  Fair odds (independent): {1/combined:.2f}')
print(f'  Actual odds: 9.79')
edge_parlay = combined * 9.79 - 1
print(f'  Edge (independent assumption): {edge_parlay:+.1%}')
if edge_parlay > 0:
    print(f'  WARNING: This edge is likely overstated due to model underdog/home bias')
else:
    print(f'  VERDICT: Negative edge at fair probability')
