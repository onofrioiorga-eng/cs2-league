"""Smart auto-coach ("托管教练") for the 3D (emsim) mode.

Input  : only the JSON views built by observation.py (pre_round_view before a round, observe_round after it)
         plus static catalog data (original tactic rules, map bomb-site points, item prices).
Output : one order per round {"buy": BuyType | None, "tactic_id": original tactic id} - always a concrete tactic.
Memory : one JSON-serialisable dict per team and map (new_memory); it is the only state the coach keeps.

This module never imports the engine and never receives a RoundReport or an engine state: everything it knows
about the opponent comes from what its own players saw / heard, the kill feed and the public round result.

Per round:
  1. economy (buy_decision): start from the original recommendation, then adjust with the score / half / decisive
     situation, our loss bonus and a public-information estimate of the opponent's economy (kill feed weapons,
     seen weapons, survivors, round results, the known loss-bonus rules).  A hard save (zeroBuy tactic) is used
     only when saving is what makes the next round a full buy.
  2. tactic (choose_tactic): Thompson sampling over the concrete original tactics of the side.  Each arm's Beta
     prior is centred on an offline prior (TACTIC_PRIOR, built by coach_eval/build_priors.py from simulated
     rounds against the original AI) plus a context bonus from the opponent model; this match's own results per
     tactic and per bomb site update the posterior.  Sampling keeps the choice unpredictable.
  3. opponent model (observe): CT set-up - distinct defenders met on each site when we reached it; T preference -
     plant site / where Ts were seen, heard or killed us, and how early they arrived (rush).
"""
import hashlib
import json
import math
import random
from functools import lru_cache
from pathlib import Path

COACH_VERSION = 1
MEMORY_VERSION = 1
BUYS = ('Pistol', 'FullBuy', 'SemiBuy', 'Force', 'Eco')
H = 12                     # rounds per regulation half (MR12)
EWMA = 0.35                # weight of the newest round in the opponent model
PRIOR_STRENGTH = 60.0      # Beta pseudo-count of the arm prior (higher = trust the prior, less exploration)
SITE_BONUS_T = 0.06        # max win-probability bonus for attacking the weaker-defended site
SITE_BONUS_CT = 0.06       # max bonus for stacking the site the opponent prefers
OWN_SITE_BONUS = 0.03      # max bonus from this match's own per-site results
REPEAT_PENALTY = 0.015     # per consecutive previous use of the same tactic (anti-predictability)
RUSH_TIME = 25.0           # seconds: Ts first met on a site before this = fast hit
GUN_SPEND = {'T': 4300, 'CT': 4800}
_DATA = Path(__file__).with_name('emsim') / 'data'

# ---------------------------------------------------------------- offline priors
# {map: {side "T"/"CT": {bucket "pistol"/"gun"/"low": {tactic_id: [effect, n]}}}}; effect = shrunk mean residual of
# the round win (vs the map/side/buy/opponent-buy baseline) when this tactic was played against the original AI.
# BEGIN PRIORS
TACTIC_PRIOR = {"ancient":{"CT":{"gun":{"default_ancient_37":[-0.0519,177],"default_ancient_38":[0.0351,172],"default_ancient_39":[-0.0993,185],"default_ancient_40":[-0.0359,174],"default_ancient_41":[-0.0416,174],"default_ancient_42":[0.0019,161],"default_ancient_43":[0.0618,175],"default_ancient_44":[-0.0454,167],"default_ancient_45":[0.1181,167],"default_ancient_46":[-0.0246,184],"default_ancient_49":[0.1108,144],"default_ancient_50":[-0.037,186],"default_ancient_51":[-0.0884,180],"default_ancient_52":[-0.0526,187],"default_ancient_53":[0.0515,167],"default_ancient_54":[0.1165,167],"default_ancient_55":[-0.0254,171],"default_ancient_56":[0.1311,187],"default_ancient_57":[-0.0683,192],"default_ancient_58":[0.0107,184],"default_ancient_61":[-0.0679,158],"default_ancient_62":[0.0309,173],"default_ancient_63":[-0.0576,178],"default_ancient_64":[-0.0415,166],"default_ancient_65":[-0.0845,172],"default_ancient_66":[-0.073,187],"default_ancient_67":[0.0722,173],"default_ancient_68":[0.054,171],"default_ancient_69":[0.0321,161],"default_ancient_70":[0.1253,177]},"low":{"default_ancient_37":[-0.0458,23],"default_ancient_38":[0.0037,26],"default_ancient_39":[0.0173,36],"default_ancient_40":[-0.0327,27],"default_ancient_41":[0.012,23],"default_ancient_42":[0.0021,33],"default_ancient_43":[0.0291,31],"default_ancient_44":[0.0083,26],"default_ancient_45":[-0.0177,35],"default_ancient_46":[-0.0058,34],"default_ancient_49":[-0.012,32],"default_ancient_50":[-0.0168,24],"default_ancient_51":[-0.0142,30],"default_ancient_52":[-0.0096,29],"default_ancient_53":[-0.0162,25],"default_ancient_54":[0.0199,26],"default_ancient_55":[-0.0288,35],"default_ancient_56":[0.0354,29],"default_ancient_57":[-0.0382,34],"default_ancient_58":[0.022,28],"default_ancient_61":[0.0174,18],"default_ancient_62":[0.0345,36],"default_ancient_63":[-0.0384,20],"default_ancient_64":[-0.0243,30],"default_ancient_65":[-0.0496,28],"default_ancient_66":[0.066,25],"default_ancient_67":[0.0253,23],"default_ancient_68":[0.0457,28],"default_ancient_69":[0.0238,31],"default_ancient_70":[0.0005,19]},"pistol":{"default_ancient_37":[0.0564,15],"default_ancient_38":[0.0104,14],"default_ancient_39":[0.0092,12],"default_ancient_40":[0.0104,14],"default_ancient_41":[-0.0267,14],"default_ancient_42":[-0.0319,17],"default_ancient_43":[0.0471,16],"default_ancient_44":[0.0114,16],"default_ancient_45":[0.0114,16],"default_ancient_46":[-0.041,23],"default_ancient_49":[0.052,35],"default_ancient_50":[-0.0762,34],"default_ancient_51":[-0.0048,18],"default_ancient_52":[0.0225,23],"default_ancient_53":[0.0303,22],"default_ancient_54":[0.0385,25],"default_ancient_55":[-0.0342,22],"default_ancient_56":[0.0314,30],"default_ancient_57":[0.0092,12],"default_ancient_58":[-0.0533,20],"default_ancient_61":[-0.0987,22],"default_ancient_62":[-0.0019,22],"default_ancient_63":[-0.067,17],"default_ancient_64":[-0.0081,14],"default_ancient_65":[-0.0345,15],"default_ancient_66":[-0.0012,11],"default_ancient_67":[0.0745,15],"default_ancient_68":[-0.0503,22],"default_ancient_69":[0.0753,28],"default_ancient_70":[0.0722,19]}},"T":{"gun":{"default_ancient_1":[0.0041,182],"default_ancient_10":[-0.0085,171],"default_ancient_13":[-0.0691,216],"default_ancient_14":[0.0609,171],"default_ancient_15":[0.0284,183],"default_ancient_16":[-0.0385,191],"default_ancient_17":[-0.0153,216],"default_ancient_18":[-0.1099,176],"default_ancient_19":[-0.0112,195],"default_ancient_2":[0.0578,195],"default_ancient_20":[0.0507,188],"default_ancient_21":[-0.0165,167],"default_ancient_22":[0.049,174],"default_ancient_25":[0.087,179],"default_ancient_26":[-0.0008,223],"default_ancient_27":[0.0559,204],"default_ancient_28":[-0.1195,191],"default_ancient_29":[-0.0551,197],"default_ancient_3":[-0.0064,189],"default_ancient_30":[0.0863,196],"default_ancient_31":[-0.0265,210],"default_ancient_32":[0.0119,182],"default_ancient_33":[0.0886,201],"default_ancient_34":[-0.0254,174],"default_ancient_4":[-0.0718,199],"default_ancient_5":[-0.0358,196],"default_ancient_6":[0.0363,175],"default_ancient_7":[-0.0277,179],"default_ancient_8":[0.0006,192],"default_ancient_9":[0.0418,173]},"low":{"default_ancient_1":[-0.0026,12],"default_ancient_10":[-0.0276,21],"default_ancient_13":[0.0028,18],"default_ancient_14":[0.066,16],"default_ancient_15":[0.0252,17],"default_ancient_16":[0.0332,13],"default_ancient_17":[-0.045,25],"default_ancient_18":[-0.058,13],"default_ancient_19":[-0.0621,11],"default_ancient_2":[0.0749,15],"default_ancient_20":[-0.0617,18],"default_ancient_21":[-0.0346,21],"default_ancient_22":[0.0054,20],"default_ancient_25":[0.0777,21],"default_ancient_26":[0.0131,14],"default_ancient_27":[-0.0409,11],"default_ancient_28":[0.005,14],"default_ancient_29":[-0.0468,18],"default_ancient_3":[0.0482,18],"default_ancient_30":[0.0686,14],"default_ancient_31":[0.0034,14],"default_ancient_32":[0.0101,16],"default_ancient_33":[0.0246,21],"default_ancient_34":[0.0027,11],"default_ancient_4":[-0.0038,14],"default_ancient_5":[-0.0658,15],"default_ancient_6":[-0.0374,27],"default_ancient_7":[0.0034,19],"default_ancient_8":[-0.003,17],"default_ancient_9":[0.0373,17]},"pistol":{"default_ancient_1":[-0.0289,19],"default_ancient_10":[0.01,15],"default_ancient_13":[-0.0628,19],"default_ancient_14":[0.0425,17],"default_ancient_15":[0.0231,24],"default_ancient_16":[-0.0369,18],"default_ancient_17":[-0.0225,22],"default_ancient_18":[0.0007,23],"default_ancient_19":[0.0389,19],"default_ancient_2":[-0.0369,18],"default_ancient_20":[-0.0119,19],"default_ancient_21":[0.0282,15],"default_ancient_22":[0.0176,16],"default_ancient_25":[0.1011,21],"default_ancient_26":[0.0231,24],"default_ancient_27":[0.0505,13],"default_ancient_28":[-0.0714,18],"default_ancient_29":[-0.0264,15],"default_ancient_3":[-0.0101,17],"default_ancient_30":[0.0827,15],"default_ancient_31":[-0.0063,22],"default_ancient_32":[-0.0063,22],"default_ancient_33":[0.066,26],"default_ancient_34":[-0.0197,18],"default_ancient_4":[-0.0271,30],"default_ancient_5":[-0.0627,11],"default_ancient_6":[0.022,19],"default_ancient_7":[-0.0167,25],"default_ancient_8":[-0.0063,22],"default_ancient_9":[-0.0458,19]}}},"anubis":{"CT":{"gun":{"default_anubis_47":[0.0177,183],"default_anubis_48":[-0.0125,177],"default_anubis_49":[-0.0233,156],"default_anubis_50":[0.0443,151],"default_anubis_51":[-0.0034,174],"default_anubis_52":[-0.0154,180],"default_anubis_53":[0.0035,153],"default_anubis_54":[-0.0223,167],"default_anubis_55":[0.1378,176],"default_anubis_56":[-0.0322,149],"default_anubis_59":[0.0275,178],"default_anubis_61":[-0.0393,181],"default_anubis_62":[-0.0097,192],"default_anubis_63":[-0.0333,183],"default_anubis_64":[-0.0022,156],"default_anubis_65":[0.083,191],"default_anubis_66":[-0.0547,177],"default_anubis_67":[0.037,168],"default_anubis_68":[0.0228,172],"default_anubis_69":[-0.069,188],"default_anubis_72":[-0.0161,193],"default_anubis_73":[-0.0581,183],"default_anubis_74":[-0.0273,171],"default_anubis_76":[-0.0639,177],"default_anubis_77":[0.0009,180],"default_anubis_78":[-0.0426,163],"default_anubis_79":[0.0618,173],"default_anubis_80":[0.005,154],"default_anubis_81":[0.0025,167],"default_anubis_82":[0.1141,169]},"low":{"default_anubis_47":[0.0302,24],"default_anubis_48":[-0.0387,19],"default_anubis_49":[-0.0173,31],"default_anubis_50":[-0.0172,30],"default_anubis_51":[0.0361,12],"default_anubis_52":[0.0062,13],"default_anubis_53":[-0.0129,24],"default_anubis_54":[-0.0107,21],"default_anubis_55":[0.0414,32],"default_anubis_56":[0.0082,30],"default_anubis_59":[-0.0188,27],"default_anubis_61":[0.0264,23],"default_anubis_62":[0.0273,26],"default_anubis_63":[-0.0027,31],"default_anubis_64":[-0.0211,30],"default_anubis_65":[0.0191,21],"default_anubis_66":[-0.0183,22],"default_anubis_67":[-0.0106,19],"default_anubis_68":[0.0356,27],"default_anubis_69":[0.0071,23],"default_anubis_72":[0.0054,34],"default_anubis_73":[-0.0135,24],"default_anubis_74":[0.0371,31],"default_anubis_76":[-0.015,27],"default_anubis_77":[0.0287,25],"default_anubis_78":[-0.0229,26],"default_anubis_79":[0.0037,29],"default_anubis_80":[0.0131,29],"default_anubis_81":[-0.0515,21],"default_anubis_82":[-0.0049,22]},"pistol":{"default_anubis_47":[-0.001,10],"default_anubis_48":[0.0099,27],"default_anubis_49":[0.0099,27],"default_anubis_50":[-0.0211,22],"default_anubis_51":[-0.0836,16],"default_anubis_52":[-0.005,17],"default_anubis_53":[-0.0163,13],"default_anubis_54":[-0.0087,14],"default_anubis_55":[0.0652,17],"default_anubis_56":[-0.0153,18],"default_anubis_59":[0.0283,14],"default_anubis_61":[0.0807,23],"default_anubis_62":[0.0756,22],"default_anubis_63":[-0.0237,24],"default_anubis_64":[0.0099,27],"default_anubis_65":[0.0283,14],"default_anubis_66":[-0.0211,22],"default_anubis_67":[0.0288,25],"default_anubis_68":[-0.005,22],"default_anubis_69":[0.0175,31],"default_anubis_72":[-0.0517,20],"default_anubis_73":[-0.0559,15],"default_anubis_74":[0.0086,19],"default_anubis_76":[-0.0304,23],"default_anubis_77":[0.0098,14],"default_anubis_78":[-0.0262,26],"default_anubis_79":[0.0214,13],"default_anubis_80":[-0.0423,19],"default_anubis_81":[-0.0541,13],"default_anubis_82":[0.0654,14]}},"T":{"gun":{"default_anubis_10":[0.1404,168],"default_anubis_11":[0.0266,173],"default_anubis_12":[-0.009,173],"default_anubis_13":[0.0334,192],"default_anubis_14":[-0.0424,170],"default_anubis_15":[0.0817,167],"default_anubis_16":[0.014,178],"default_anubis_18":[0.0578,166],"default_anubis_19":[0.0589,176],"default_anubis_20":[0.0387,169],"default_anubis_23":[-0.1387,166],"default_anubis_24":[-0.0504,153],"default_anubis_25":[0.0553,194],"default_anubis_26":[-0.0878,217],"default_anubis_27":[-0.0531,170],"default_anubis_28":[-0.0732,167],"default_anubis_29":[-0.0358,168],"default_anubis_30":[0.0436,176],"default_anubis_31":[-0.023,163],"default_anubis_32":[0.0736,185],"default_anubis_35":[0.0162,180],"default_anubis_36":[0.026,174],"default_anubis_37":[0.0569,149],"default_anubis_38":[-0.005,175],"default_anubis_39":[0.0271,166],"default_anubis_40":[0.0745,205],"default_anubis_41":[-0.0549,165],"default_anubis_42":[-0.0508,186],"default_anubis_43":[-0.0156,192],"default_anubis_44":[-0.118,188]},"low":{"default_anubis_10":[0.0363,37],"default_anubis_11":[0.0267,14],"default_anubis_12":[0.0198,23],"default_anubis_13":[0.0775,15],"default_anubis_14":[-0.0075,24],"default_anubis_15":[-0.0157,25],"default_anubis_16":[0.0381,23],"default_anubis_18":[0.0404,25],"default_anubis_19":[-0.0062,21],"default_anubis_20":[-0.0435,19],"default_anubis_23":[-0.0343,19],"default_anubis_24":[-0.0366,23],"default_anubis_25":[0.024,13],"default_anubis_26":[-0.041,19],"default_anubis_27":[0.0323,17],"default_anubis_28":[-0.0175,33],"default_anubis_29":[-0.024,19],"default_anubis_30":[0.0302,19],"default_anubis_31":[-0.0176,13],"default_anubis_32":[0.0072,19],"default_anubis_35":[-0.0436,14],"default_anubis_36":[0.0183,18],"default_anubis_37":[0.0444,21],"default_anubis_38":[-0.051,17],"default_anubis_39":[-0.0292,20],"default_anubis_40":[0.0021,9],"default_anubis_41":[0.0402,28],"default_anubis_42":[-0.0624,20],"default_anubis_43":[0.0158,24],"default_anubis_44":[-0.0205,18]},"pistol":{"default_anubis_10":[0.072,23],"default_anubis_11":[-0.0233,23],"default_anubis_12":[0.0129,16],"default_anubis_13":[-0.0069,14],"default_anubis_14":[0.0551,29],"default_anubis_15":[0.1247,19],"default_anubis_16":[0.0759,15],"default_anubis_18":[-0.0304,17],"default_anubis_19":[0.0402,23],"default_anubis_20":[0.0402,23],"default_anubis_23":[-0.0448,19],"default_anubis_24":[-0.0655,17],"default_anubis_25":[-0.0391,23],"default_anubis_26":[-0.0058,25],"default_anubis_27":[-0.0764,16],"default_anubis_28":[-0.0722,18],"default_anubis_29":[-0.064,27],"default_anubis_30":[0.0486,16],"default_anubis_31":[0.0129,16],"default_anubis_32":[0.025,25],"default_anubis_35":[0.0577,15],"default_anubis_36":[-0.0205,18],"default_anubis_37":[-0.0205,18],"default_anubis_38":[-0.035,20],"default_anubis_39":[0.015,20],"default_anubis_40":[0.0312,18],"default_anubis_41":[-0.048,17],"default_anubis_42":[0.0016,13],"default_anubis_43":[0.0577,15],"default_anubis_44":[-0.0163,22]}}},"dust":{"CT":{"gun":{"default_dust_37":[-0.0151,192],"default_dust_38":[-0.0709,163],"default_dust_39":[-0.0245,166],"default_dust_40":[-0.0148,177],"default_dust_41":[0.0332,162],"default_dust_42":[-0.0391,172],"default_dust_43":[0.038,182],"default_dust_44":[0.0571,147],"default_dust_45":[0.1212,191],"default_dust_46":[-0.0238,175],"default_dust_49":[0.1078,188],"default_dust_50":[0.0342,164],"default_dust_51":[0.0314,163],"default_dust_52":[-0.056,182],"default_dust_53":[0.04,178],"default_dust_54":[0.0315,183],"default_dust_55":[-0.0385,180],"default_dust_56":[0.0311,189],"default_dust_57":[-0.0298,179],"default_dust_58":[-0.041,185],"default_dust_61":[-0.0474,164],"default_dust_62":[-0.0355,141],"default_dust_63":[0.0116,192],"default_dust_64":[-0.0917,160],"default_dust_65":[-0.0634,191],"default_dust_66":[0.0537,185],"default_dust_67":[0.0154,159],"default_dust_68":[-0.068,189],"default_dust_69":[0.0276,187],"default_dust_70":[0.0493,157]},"low":{"default_dust_37":[0.005,30],"default_dust_38":[-0.0108,23],"default_dust_39":[-0.0145,39],"default_dust_40":[0.0183,24],"default_dust_41":[0.0453,32],"default_dust_42":[0.0425,25],"default_dust_43":[0.0135,22],"default_dust_44":[0.0467,28],"default_dust_45":[-0.0127,29],"default_dust_46":[-0.0141,17],"default_dust_49":[-0.0188,29],"default_dust_50":[0.0453,24],"default_dust_51":[0.0182,22],"default_dust_52":[-0.0096,26],"default_dust_53":[0.0,22],"default_dust_54":[-0.0016,15],"default_dust_55":[-0.0199,35],"default_dust_56":[0.032,19],"default_dust_57":[-0.0036,27],"default_dust_58":[-0.0142,27],"default_dust_61":[-0.0347,35],"default_dust_62":[0.0452,26],"default_dust_63":[0.0172,30],"default_dust_64":[-0.0536,28],"default_dust_65":[-0.0149,27],"default_dust_66":[-0.0704,28],"default_dust_67":[-0.0195,21],"default_dust_68":[0.0065,31],"default_dust_69":[-0.0095,25],"default_dust_70":[0.031,29]},"pistol":{"default_dust_37":[-0.0237,13],"default_dust_38":[0.0063,23],"default_dust_39":[-0.0743,16],"default_dust_40":[0.0211,17],"default_dust_41":[-0.0247,18],"default_dust_42":[-0.0666,17],"default_dust_43":[0.0489,22],"default_dust_44":[0.0063,23],"default_dust_45":[-0.035,19],"default_dust_46":[0.0443,18],"default_dust_49":[0.0497,19],"default_dust_50":[0.0277,27],"default_dust_51":[-0.0858,19],"default_dust_52":[0.0387,17],"default_dust_53":[-0.0131,33],"default_dust_54":[-0.0479,22],"default_dust_55":[-0.0419,18],"default_dust_56":[-0.0219,21],"default_dust_57":[0.0738,17],"default_dust_58":[0.0601,21],"default_dust_61":[-0.035,14],"default_dust_62":[-0.0007,30],"default_dust_63":[-0.0237,13],"default_dust_64":[-0.0219,21],"default_dust_65":[-0.0095,15],"default_dust_66":[-0.0207,16],"default_dust_67":[0.045,15],"default_dust_68":[-0.007,10],"default_dust_69":[0.0158,19],"default_dust_70":[0.0539,23]}},"T":{"gun":{"default_dust_1":[0.0373,177],"default_dust_10":[-0.0875,171],"default_dust_13":[-0.1539,169],"default_dust_14":[-0.0671,178],"default_dust_15":[-0.0408,188],"default_dust_16":[-0.0895,179],"default_dust_17":[0.0993,178],"default_dust_18":[-0.0728,175],"default_dust_19":[0.0474,167],"default_dust_2":[0.0612,205],"default_dust_20":[0.1215,189],"default_dust_21":[0.103,167],"default_dust_22":[0.0742,188],"default_dust_25":[0.0738,181],"default_dust_26":[-0.1041,180],"default_dust_27":[0.0304,169],"default_dust_28":[-0.024,175],"default_dust_29":[0.0115,191],"default_dust_3":[-0.0125,184],"default_dust_30":[0.0174,167],"default_dust_31":[-0.0319,159],"default_dust_32":[-0.0698,173],"default_dust_33":[0.079,191],"default_dust_34":[0.1105,161],"default_dust_4":[0.0577,184],"default_dust_5":[-0.067,194],"default_dust_6":[-0.0032,157],"default_dust_7":[-0.0715,151],"default_dust_8":[-0.1239,181],"default_dust_9":[0.1012,163]},"low":{"default_dust_1":[0.018,24],"default_dust_10":[-0.0289,30],"default_dust_13":[-0.0271,24],"default_dust_14":[-0.0112,19],"default_dust_15":[-0.0354,19],"default_dust_16":[0.0245,30],"default_dust_17":[0.0279,25],"default_dust_18":[0.042,20],"default_dust_19":[0.0136,18],"default_dust_2":[0.013,27],"default_dust_20":[-0.0388,25],"default_dust_21":[0.0231,20],"default_dust_22":[0.0191,21],"default_dust_25":[0.0499,27],"default_dust_26":[-0.0104,19],"default_dust_27":[-0.0562,36],"default_dust_28":[-0.046,18],"default_dust_29":[0.031,19],"default_dust_3":[-0.0033,19],"default_dust_30":[0.0116,27],"default_dust_31":[-0.0315,32],"default_dust_32":[-0.0552,34],"default_dust_33":[0.1006,22],"default_dust_34":[-0.029,22],"default_dust_4":[0.0756,23],"default_dust_5":[-0.0282,15],"default_dust_6":[-0.0294,24],"default_dust_7":[0.0547,23],"default_dust_8":[-0.0279,22],"default_dust_9":[-0.0176,20]},"pistol":{"default_dust_1":[0.038,22],"default_dust_10":[-0.0128,20],"default_dust_13":[0.0035,11],"default_dust_14":[-0.0671,18],"default_dust_15":[0.0058,22],"default_dust_16":[0.0387,24],"default_dust_17":[0.0441,15],"default_dust_18":[-0.0734,19],"default_dust_19":[0.0283,19],"default_dust_2":[-0.005,12],"default_dust_20":[0.0114,19],"default_dust_21":[0.0176,16],"default_dust_22":[0.0246,13],"default_dust_25":[0.095,21],"default_dust_26":[-0.0609,25],"default_dust_27":[-0.0056,19],"default_dust_28":[-0.0225,19],"default_dust_29":[0.0058,22],"default_dust_3":[0.0243,26],"default_dust_30":[-0.0164,30],"default_dust_31":[-0.0361,21],"default_dust_32":[-0.0593,30],"default_dust_33":[0.0706,20],"default_dust_34":[0.0246,13],"default_dust_4":[0.0622,23],"default_dust_5":[-0.0104,22],"default_dust_6":[0.0039,20],"default_dust_7":[-0.0079,17],"default_dust_8":[-0.0766,14],"default_dust_9":[-0.0193,9]}}},"inferno":{"CT":{"gun":{"default_inferno_37":[0.0069,193],"default_inferno_38":[-0.0595,178],"default_inferno_39":[-0.0888,158],"default_inferno_40":[0.0631,177],"default_inferno_41":[-0.0502,198],"default_inferno_42":[0.01,159],"default_inferno_43":[0.0112,183],"default_inferno_44":[0.034,172],"default_inferno_45":[0.1317,175],"default_inferno_46":[-0.0333,169],"default_inferno_49":[-0.0165,192],"default_inferno_50":[0.0109,175],"default_inferno_51":[-0.0135,177],"default_inferno_52":[0.0137,183],"default_inferno_53":[-0.0158,190],"default_inferno_54":[0.0637,160],"default_inferno_55":[0.0026,171],"default_inferno_56":[0.0613,185],"default_inferno_57":[-0.0699,179],"default_inferno_58":[-0.0119,171],"default_inferno_61":[-0.0523,178],"default_inferno_62":[0.0154,175],"default_inferno_63":[-0.0414,164],"default_inferno_64":[-0.0386,181],"default_inferno_65":[-0.0448,167],"default_inferno_66":[-0.03,178],"default_inferno_67":[0.0563,198],"default_inferno_68":[0.0487,159],"default_inferno_69":[0.0363,174],"default_inferno_70":[-0.0082,177]},"low":{"default_inferno_37":[0.0036,27],"default_inferno_38":[0.0038,31],"default_inferno_39":[-0.0038,28],"default_inferno_40":[-0.0216,29],"default_inferno_41":[0.043,21],"default_inferno_42":[-0.014,23],"default_inferno_43":[0.001,23],"default_inferno_44":[-0.0259,31],"default_inferno_45":[0.0981,34],"default_inferno_46":[-0.0082,29],"default_inferno_49":[0.0185,37],"default_inferno_50":[0.0093,24],"default_inferno_51":[-0.0523,29],"default_inferno_52":[-0.0298,34],"default_inferno_53":[-0.019,30],"default_inferno_54":[0.0336,24],"default_inferno_55":[-0.0204,26],"default_inferno_56":[0.088,32],"default_inferno_57":[-0.0165,22],"default_inferno_58":[0.0114,23],"default_inferno_61":[-0.0054,20],"default_inferno_62":[-0.0298,30],"default_inferno_63":[-0.0054,24],"default_inferno_64":[-0.0223,23],"default_inferno_65":[-0.0472,25],"default_inferno_66":[-0.0143,33],"default_inferno_67":[-0.0069,30],"default_inferno_68":[-0.014,31],"default_inferno_69":[0.0253,29],"default_inferno_70":[-0.0313,35]},"pistol":{"default_inferno_37":[-0.027,19],"default_inferno_38":[-0.034,22],"default_inferno_39":[-0.034,22],"default_inferno_40":[-0.0105,15],"default_inferno_41":[0.0329,18],"default_inferno_42":[-0.0183,20],"default_inferno_43":[-0.0663,22],"default_inferno_44":[-0.0427,21],"default_inferno_45":[0.0172,14],"default_inferno_46":[-0.041,10],"default_inferno_49":[0.0061,23],"default_inferno_50":[0.065,20],"default_inferno_51":[0.065,20],"default_inferno_52":[-0.021,10],"default_inferno_53":[-0.0533,18],"default_inferno_54":[0.0441,15],"default_inferno_55":[-0.0103,17],"default_inferno_56":[0.0889,26],"default_inferno_57":[0.0238,19],"default_inferno_58":[0.0077,15],"default_inferno_61":[-0.0427,21],"default_inferno_62":[-0.0109,11],"default_inferno_63":[0.0196,29],"default_inferno_64":[0.0305,22],"default_inferno_65":[0.0238,19],"default_inferno_66":[-0.0019,24],"default_inferno_67":[0.0144,22],"default_inferno_68":[-0.0286,15],"default_inferno_69":[-0.0018,22],"default_inferno_70":[-0.0256,23]}},"T":{"gun":{"default_inferno_1":[0.0269,153],"default_inferno_10":[-0.0482,190],"default_inferno_13":[-0.0046,186],"default_inferno_14":[0.072,177],"default_inferno_15":[0.0704,173],"default_inferno_16":[-0.076,187],"default_inferno_17":[-0.0273,179],"default_inferno_18":[-0.1255,185],"default_inferno_19":[0.03,186],"default_inferno_2":[0.0264,189],"default_inferno_20":[-0.0235,156],"default_inferno_21":[0.0833,186],"default_inferno_22":[-0.0097,197],"default_inferno_25":[-0.0032,205],"default_inferno_26":[0.0185,192],"default_inferno_27":[0.0023,182],"default_inferno_28":[-0.0144,195],"default_inferno_29":[0.0061,183],"default_inferno_3":[-0.0015,174],"default_inferno_30":[0.0497,182],"default_inferno_31":[-0.0623,198],"default_inferno_32":[-0.0127,186],"default_inferno_33":[0.0889,170],"default_inferno_34":[0.0337,165],"default_inferno_4":[-0.0541,192],"default_inferno_5":[-0.1046,175],"default_inferno_6":[0.0332,182],"default_inferno_7":[-0.0253,173],"default_inferno_8":[0.1018,179],"default_inferno_9":[0.0021,211]},"low":{"default_inferno_1":[0.035,19],"default_inferno_10":[0.0214,26],"default_inferno_13":[-0.0144,15],"default_inferno_14":[0.0116,21],"default_inferno_15":[-0.0072,27],"default_inferno_16":[0.0207,18],"default_inferno_17":[-0.0366,15],"default_inferno_18":[-0.0341,31],"default_inferno_19":[-0.0067,22],"default_inferno_2":[0.0119,18],"default_inferno_20":[-0.0001,19],"default_inferno_21":[0.0405,13],"default_inferno_22":[-0.0191,16],"default_inferno_25":[-0.0071,27],"default_inferno_26":[0.0093,23],"default_inferno_27":[0.0402,19],"default_inferno_28":[0.0025,17],"default_inferno_29":[-0.0119,21],"default_inferno_3":[-0.016,17],"default_inferno_30":[-0.0205,21],"default_inferno_31":[-0.0213,21],"default_inferno_32":[-0.0041,18],"default_inferno_33":[0.0153,17],"default_inferno_34":[0.0118,14],"default_inferno_4":[-0.0503,17],"default_inferno_5":[-0.0142,21],"default_inferno_6":[0.038,16],"default_inferno_7":[-0.0005,26],"default_inferno_8":[0.0093,22],"default_inferno_9":[-0.0069,22]},"pistol":{"default_inferno_1":[0.011,16],"default_inferno_10":[0.0542,21],"default_inferno_13":[-0.0408,11],"default_inferno_14":[0.0291,18],"default_inferno_15":[0.0377,17],"default_inferno_16":[-0.0149,17],"default_inferno_17":[-0.0481,24],"default_inferno_18":[-0.0368,27],"default_inferno_19":[0.0456,24],"default_inferno_2":[0.0294,20],"default_inferno_20":[0.0459,22],"default_inferno_21":[-0.0083,25],"default_inferno_22":[-0.0607,26],"default_inferno_25":[0.0459,22],"default_inferno_26":[-0.047,19],"default_inferno_27":[-0.0013,24],"default_inferno_28":[-0.0053,18],"default_inferno_29":[-0.0324,17],"default_inferno_3":[0.0628,20],"default_inferno_30":[0.0377,15],"default_inferno_31":[-0.0638,24],"default_inferno_32":[-0.0408,11],"default_inferno_33":[0.0099,14],"default_inferno_34":[0.0195,15],"default_inferno_4":[-0.0,13],"default_inferno_5":[-0.0889,31],"default_inferno_6":[0.047,14],"default_inferno_7":[-0.0248,16],"default_inferno_8":[0.0297,22],"default_inferno_9":[0.0014,15]}}},"mirage":{"CT":{"gun":{"default_mirage_37":[-0.081,193],"default_mirage_38":[-0.0521,187],"default_mirage_39":[-0.081,171],"default_mirage_40":[0.0254,169],"default_mirage_41":[-0.0374,160],"default_mirage_42":[0.0696,194],"default_mirage_43":[0.0277,190],"default_mirage_44":[-0.0148,164],"default_mirage_45":[0.0808,148],"default_mirage_46":[-0.0513,170],"default_mirage_49":[-0.03,178],"default_mirage_50":[-0.0078,192],"default_mirage_51":[-0.0124,163],"default_mirage_52":[0.0056,169],"default_mirage_53":[-0.0702,177],"default_mirage_54":[0.0049,169],"default_mirage_55":[0.009,172],"default_mirage_56":[0.0965,182],"default_mirage_57":[-0.0345,186],"default_mirage_58":[0.0571,166],"default_mirage_61":[-0.0348,170],"default_mirage_62":[0.0181,186],"default_mirage_63":[0.0288,190],"default_mirage_64":[-0.057,180],"default_mirage_65":[-0.0333,178],"default_mirage_66":[0.0334,191],"default_mirage_67":[0.1193,174],"default_mirage_68":[-0.012,159],"default_mirage_69":[-0.0268,179],"default_mirage_70":[0.0391,199]},"low":{"default_mirage_37":[-0.0252,26],"default_mirage_38":[-0.0205,18],"default_mirage_39":[0.0123,25],"default_mirage_40":[-0.015,27],"default_mirage_41":[-0.0373,36],"default_mirage_42":[0.0188,22],"default_mirage_43":[0.0313,38],"default_mirage_44":[-0.0262,23],"default_mirage_45":[0.0587,19],"default_mirage_46":[-0.0104,23],"default_mirage_49":[-0.0577,26],"default_mirage_50":[-0.0066,27],"default_mirage_51":[-0.0465,34],"default_mirage_52":[-0.0566,38],"default_mirage_53":[0.0398,27],"default_mirage_54":[0.0144,21],"default_mirage_55":[-0.0081,17],"default_mirage_56":[0.0492,27],"default_mirage_57":[-0.0358,26],"default_mirage_58":[0.0127,28],"default_mirage_61":[-0.0361,27],"default_mirage_62":[0.0234,24],"default_mirage_63":[0.0174,25],"default_mirage_64":[0.0151,28],"default_mirage_65":[0.0063,17],"default_mirage_66":[0.0244,23],"default_mirage_67":[0.0126,38],"default_mirage_68":[-0.0061,28],"default_mirage_69":[-0.0089,25],"default_mirage_70":[0.0561,17]},"pistol":{"default_mirage_37":[-0.0718,15],"default_mirage_38":[-0.0223,12],"default_mirage_39":[0.0373,15],"default_mirage_40":[-0.0065,14],"default_mirage_41":[-0.03,18],"default_mirage_42":[0.0241,21],"default_mirage_43":[0.0511,20],"default_mirage_44":[-0.0141,25],"default_mirage_45":[0.0344,20],"default_mirage_46":[-0.0078,26],"default_mirage_49":[-0.0128,18],"default_mirage_50":[-0.0274,23],"default_mirage_51":[-0.0098,16],"default_mirage_52":[-0.0331,13],"default_mirage_53":[-0.0156,20],"default_mirage_54":[0.0801,13],"default_mirage_55":[-0.0206,24],"default_mirage_56":[0.0511,20],"default_mirage_57":[-0.0519,24],"default_mirage_58":[0.0971,29],"default_mirage_61":[-0.0251,21],"default_mirage_62":[-0.0128,18],"default_mirage_63":[0.0562,18],"default_mirage_64":[0.0106,24],"default_mirage_65":[0.0043,28],"default_mirage_66":[0.0141,22],"default_mirage_67":[-0.03,18],"default_mirage_68":[0.026,16],"default_mirage_69":[-0.0223,12],"default_mirage_70":[-0.0057,19]}},"T":{"gun":{"default_mirage_1":[0.0286,201],"default_mirage_10":[-0.0489,177],"default_mirage_13":[0.0046,191],"default_mirage_14":[0.0039,212],"default_mirage_15":[0.0371,173],"default_mirage_16":[0.0234,192],"default_mirage_17":[0.0629,186],"default_mirage_18":[-0.1729,198],"default_mirage_19":[0.0595,184],"default_mirage_2":[-0.0916,173],"default_mirage_20":[0.0302,169],"default_mirage_21":[-0.0067,171],"default_mirage_22":[0.0521,178],"default_mirage_25":[-0.0009,172],"default_mirage_26":[0.0229,171],"default_mirage_27":[0.0349,164],"default_mirage_28":[-0.0467,173],"default_mirage_29":[-0.0356,207],"default_mirage_3":[-0.0088,189],"default_mirage_30":[0.0232,190],"default_mirage_31":[-0.0389,152],"default_mirage_32":[-0.0229,162],"default_mirage_33":[-0.019,192],"default_mirage_34":[0.0957,180],"default_mirage_4":[0.0039,199],"default_mirage_5":[-0.029,185],"default_mirage_6":[0.0555,185],"default_mirage_7":[0.0406,187],"default_mirage_8":[0.0044,176],"default_mirage_9":[0.0808,180]},"low":{"default_mirage_1":[-0.0409,20],"default_mirage_10":[-0.0747,18],"default_mirage_13":[-0.0054,20],"default_mirage_14":[0.0111,23],"default_mirage_15":[-0.0105,29],"default_mirage_16":[0.0487,17],"default_mirage_17":[-0.005,25],"default_mirage_18":[-0.033,21],"default_mirage_19":[-0.0142,23],"default_mirage_2":[0.0175,28],"default_mirage_20":[-0.0248,28],"default_mirage_21":[-0.0202,22],"default_mirage_22":[0.021,14],"default_mirage_25":[-0.0003,18],"default_mirage_26":[0.0136,21],"default_mirage_27":[-0.02,21],"default_mirage_28":[-0.0118,21],"default_mirage_29":[0.0309,17],"default_mirage_3":[0.025,29],"default_mirage_30":[0.0251,14],"default_mirage_31":[0.0066,24],"default_mirage_32":[-0.0389,15],"default_mirage_33":[-0.0404,26],"default_mirage_34":[0.0098,32],"default_mirage_4":[0.009,27],"default_mirage_5":[0.0096,25],"default_mirage_6":[0.0794,17],"default_mirage_7":[0.0393,23],"default_mirage_8":[-0.0007,21],"default_mirage_9":[0.0048,23]},"pistol":{"default_mirage_1":[-0.0204,22],"default_mirage_10":[-0.0849,22],"default_mirage_13":[-0.0099,14],"default_mirage_14":[-0.0147,19],"default_mirage_15":[0.0362,19],"default_mirage_16":[-0.0275,23],"default_mirage_17":[0.0452,16],"default_mirage_18":[-0.0626,26],"default_mirage_19":[0.0131,26],"default_mirage_2":[-0.0,15],"default_mirage_20":[-0.0256,25],"default_mirage_21":[-0.0459,21],"default_mirage_22":[-0.0545,15],"default_mirage_25":[0.0283,26],"default_mirage_26":[-0.0147,19],"default_mirage_27":[0.036,23],"default_mirage_28":[0.0365,13],"default_mirage_29":[-0.0316,19],"default_mirage_3":[-0.0147,19],"default_mirage_30":[0.028,22],"default_mirage_31":[0.0278,20],"default_mirage_32":[0.0538,17],"default_mirage_33":[-0.0201,13],"default_mirage_34":[-0.0204,22],"default_mirage_4":[0.0701,19],"default_mirage_5":[-0.0655,19],"default_mirage_6":[0.0187,17],"default_mirage_7":[0.0602,22],"default_mirage_8":[0.0274,16],"default_mirage_9":[0.0925,22]}}},"nuke":{"CT":{"gun":{"default_nuke_37":[-0.0087,172],"default_nuke_38":[0.003,187],"default_nuke_39":[0.0836,182],"default_nuke_40":[-0.0362,147],"default_nuke_41":[-0.0204,186],"default_nuke_42":[-0.0437,148],"default_nuke_43":[0.0431,183],"default_nuke_44":[0.004,185],"default_nuke_45":[-0.0344,160],"default_nuke_46":[-0.0166,178],"default_nuke_49":[0.0039,154],"default_nuke_50":[-0.0074,190],"default_nuke_51":[-0.0873,181],"default_nuke_52":[0.0026,173],"default_nuke_53":[-0.0445,160],"default_nuke_54":[-0.0054,160],"default_nuke_55":[0.0204,151],"default_nuke_56":[0.0784,173],"default_nuke_57":[-0.0314,155],"default_nuke_58":[0.0374,212],"default_nuke_61":[-0.067,158],"default_nuke_62":[-0.0075,169],"default_nuke_63":[-0.0381,159],"default_nuke_64":[0.0208,183],"default_nuke_65":[-0.069,180],"default_nuke_66":[0.0983,189],"default_nuke_67":[0.1232,185],"default_nuke_68":[-0.009,179],"default_nuke_69":[0.0083,170],"default_nuke_70":[0.0265,172]},"low":{"default_nuke_37":[-0.0342,21],"default_nuke_38":[-0.0089,14],"default_nuke_39":[0.0301,19],"default_nuke_40":[-0.0785,28],"default_nuke_41":[0.0463,33],"default_nuke_42":[-0.0203,14],"default_nuke_43":[0.0187,32],"default_nuke_44":[0.0343,29],"default_nuke_45":[0.0024,27],"default_nuke_46":[-0.0499,33],"default_nuke_49":[-0.0289,31],"default_nuke_50":[-0.0254,22],"default_nuke_51":[-0.0194,27],"default_nuke_52":[-0.0271,16],"default_nuke_53":[0.0038,32],"default_nuke_54":[0.0318,30],"default_nuke_55":[-0.0118,31],"default_nuke_56":[0.0163,24],"default_nuke_57":[0.0035,25],"default_nuke_58":[0.0563,23],"default_nuke_61":[-0.0165,26],"default_nuke_62":[0.0515,28],"default_nuke_63":[0.0343,29],"default_nuke_64":[-0.0007,24],"default_nuke_65":[0.0165,30],"default_nuke_66":[0.0265,27],"default_nuke_67":[0.068,29],"default_nuke_68":[-0.0573,31],"default_nuke_69":[-0.0142,26],"default_nuke_70":[-0.0097,20]},"pistol":{"default_nuke_37":[0.0311,19],"default_nuke_38":[-0.0283,20],"default_nuke_39":[-0.0365,27],"default_nuke_40":[0.0297,28],"default_nuke_41":[0.0142,19],"default_nuke_42":[0.0428,23],"default_nuke_43":[-0.0192,17],"default_nuke_44":[-0.0005,15],"default_nuke_45":[0.0289,21],"default_nuke_46":[0.011,23],"default_nuke_49":[0.0064,18],"default_nuke_50":[-0.0186,15],"default_nuke_51":[-0.045,20],"default_nuke_52":[0.005,20],"default_nuke_53":[-0.0457,16],"default_nuke_54":[0.0465,14],"default_nuke_55":[-0.0197,19],"default_nuke_56":[0.0989,19],"default_nuke_57":[0.0079,16],"default_nuke_58":[0.0614,16],"default_nuke_61":[-0.0663,27],"default_nuke_62":[-0.0366,21],"default_nuke_63":[0.051,17],"default_nuke_64":[-0.0212,25],"default_nuke_65":[-0.0367,19],"default_nuke_66":[0.055,20],"default_nuke_67":[0.0079,16],"default_nuke_68":[-0.0368,17],"default_nuke_69":[-0.0005,15],"default_nuke_70":[-0.0366,21]}},"T":{"gun":{"default_nuke_1":[0.0834,189],"default_nuke_10":[0.0129,191],"default_nuke_13":[-0.0753,171],"default_nuke_14":[-0.0857,173],"default_nuke_15":[0.0781,170],"default_nuke_16":[-0.0335,191],"default_nuke_17":[0.0193,175],"default_nuke_18":[0.0365,192],"default_nuke_19":[0.0152,166],"default_nuke_2":[0.0611,189],"default_nuke_20":[-0.0353,175],"default_nuke_21":[-0.0084,154],"default_nuke_22":[-0.0084,184],"default_nuke_25":[-0.0449,148],"default_nuke_26":[0.066,164],"default_nuke_27":[-0.0751,170],"default_nuke_28":[-0.0362,159],"default_nuke_29":[0.0504,182],"default_nuke_3":[0.0302,183],"default_nuke_30":[-0.0384,178],"default_nuke_31":[-0.1337,196],"default_nuke_32":[0.0012,181],"default_nuke_33":[-0.0022,180],"default_nuke_34":[-0.0459,152],"default_nuke_4":[0.0624,178],"default_nuke_5":[-0.0729,175],"default_nuke_6":[0.1076,188],"default_nuke_7":[-0.0876,185],"default_nuke_8":[0.001,177],"default_nuke_9":[0.1139,184]},"low":{"default_nuke_1":[0.0878,24],"default_nuke_10":[0.0215,20],"default_nuke_13":[-0.0026,26],"default_nuke_14":[-0.0744,18],"default_nuke_15":[-0.0289,16],"default_nuke_16":[-0.0098,17],"default_nuke_17":[-0.0273,22],"default_nuke_18":[-0.0365,19],"default_nuke_19":[0.0417,10],"default_nuke_2":[0.0156,18],"default_nuke_20":[0.0186,24],"default_nuke_21":[0.0047,21],"default_nuke_22":[0.0292,19],"default_nuke_25":[-0.0039,21],"default_nuke_26":[0.0127,19],"default_nuke_27":[-0.0416,20],"default_nuke_28":[-0.0095,21],"default_nuke_29":[0.042,14],"default_nuke_3":[0.0482,19],"default_nuke_30":[-0.0481,15],"default_nuke_31":[-0.0244,12],"default_nuke_32":[-0.0136,19],"default_nuke_33":[0.0103,16],"default_nuke_34":[-0.0207,20],"default_nuke_4":[0.0011,26],"default_nuke_5":[-0.0077,16],"default_nuke_6":[0.0399,22],"default_nuke_7":[-0.0252,22],"default_nuke_8":[-0.0195,18],"default_nuke_9":[0.0376,25]},"pistol":{"default_nuke_1":[0.0423,13],"default_nuke_10":[-0.0057,16],"default_nuke_13":[0.0204,17],"default_nuke_14":[0.0267,20],"default_nuke_15":[0.0413,22],"default_nuke_16":[0.002,19],"default_nuke_17":[-0.0151,21],"default_nuke_18":[0.0764,15],"default_nuke_19":[-0.0075,24],"default_nuke_2":[0.03,16],"default_nuke_20":[-0.0593,16],"default_nuke_21":[-0.0052,14],"default_nuke_22":[-0.0603,27],"default_nuke_25":[-0.0067,20],"default_nuke_26":[0.0324,23],"default_nuke_27":[-0.0319,19],"default_nuke_28":[-0.0006,27],"default_nuke_29":[0.0165,23],"default_nuke_3":[0.0679,26],"default_nuke_30":[-0.0234,18],"default_nuke_31":[0.0036,15],"default_nuke_32":[-0.0593,16],"default_nuke_33":[-0.0319,19],"default_nuke_34":[-0.0332,13],"default_nuke_4":[-0.0062,18],"default_nuke_5":[-0.0233,20],"default_nuke_6":[-0.0,25],"default_nuke_7":[-0.0873,15],"default_nuke_8":[0.0341,21],"default_nuke_9":[0.0218,15]}}},"overpass":{"CT":{"gun":{"default_overpass_37":[0.0283,150],"default_overpass_38":[-0.0492,166],"default_overpass_39":[0.0033,170],"default_overpass_40":[-0.0027,185],"default_overpass_41":[-0.0738,201],"default_overpass_42":[0.0685,215],"default_overpass_43":[-0.0372,180],"default_overpass_44":[-0.017,180],"default_overpass_45":[0.0561,173],"default_overpass_46":[-0.0068,180],"default_overpass_49":[-0.0662,170],"default_overpass_50":[-0.0162,158],"default_overpass_51":[-0.0841,185],"default_overpass_52":[-0.0058,181],"default_overpass_53":[0.0438,158],"default_overpass_54":[-0.0008,159],"default_overpass_55":[0.04,172],"default_overpass_56":[0.0505,175],"default_overpass_57":[-0.0195,155],"default_overpass_58":[0.0212,195],"default_overpass_61":[0.0295,192],"default_overpass_62":[-0.0084,182],"default_overpass_63":[-0.0051,194],"default_overpass_64":[0.0399,191],"default_overpass_65":[-0.0033,188],"default_overpass_66":[-0.0683,173],"default_overpass_67":[0.0494,196],"default_overpass_68":[0.0163,173],"default_overpass_69":[0.0134,174],"default_overpass_70":[-0.0341,167]},"low":{"default_overpass_37":[0.0196,23],"default_overpass_38":[-0.0181,20],"default_overpass_39":[-0.0516,32],"default_overpass_40":[0.011,28],"default_overpass_41":[-0.0184,28],"default_overpass_42":[0.0186,25],"default_overpass_43":[-0.0268,31],"default_overpass_44":[-0.0056,29],"default_overpass_45":[0.0406,34],"default_overpass_46":[0.002,31],"default_overpass_49":[-0.0315,24],"default_overpass_50":[0.0518,20],"default_overpass_51":[-0.0223,28],"default_overpass_52":[-0.0054,20],"default_overpass_53":[0.0036,19],"default_overpass_54":[-0.0157,22],"default_overpass_55":[0.0059,33],"default_overpass_56":[0.0093,34],"default_overpass_57":[-0.0038,27],"default_overpass_58":[0.0349,35],"default_overpass_61":[0.0227,36],"default_overpass_62":[-0.0131,38],"default_overpass_63":[0.0191,34],"default_overpass_64":[0.0099,43],"default_overpass_65":[-0.0254,26],"default_overpass_66":[0.0177,29],"default_overpass_67":[-0.0502,20],"default_overpass_68":[0.0251,22],"default_overpass_69":[-0.0224,24],"default_overpass_70":[0.0316,26]},"pistol":{"default_overpass_37":[0.0732,9],"default_overpass_38":[0.0661,23],"default_overpass_39":[0.0374,18],"default_overpass_40":[0.0202,18],"default_overpass_41":[-0.004,17],"default_overpass_42":[0.0944,19],"default_overpass_43":[0.0067,16],"default_overpass_44":[0.0435,19],"default_overpass_45":[0.04,24],"default_overpass_46":[-0.0112,16],"default_overpass_49":[0.006,21],"default_overpass_50":[0.0202,18],"default_overpass_51":[-0.0268,21],"default_overpass_52":[0.0343,23],"default_overpass_53":[-0.0449,14],"default_overpass_54":[0.0034,13],"default_overpass_55":[0.0034,13],"default_overpass_56":[-0.0451,23],"default_overpass_57":[-0.0314,25],"default_overpass_58":[-0.0401,26],"default_overpass_61":[-0.004,17],"default_overpass_62":[-0.0199,22],"default_overpass_63":[-0.0419,28],"default_overpass_64":[-0.0143,18],"default_overpass_65":[-0.0582,19],"default_overpass_66":[-0.029,16],"default_overpass_67":[-0.0215,17],"default_overpass_68":[-0.066,18],"default_overpass_69":[-0.016,25],"default_overpass_70":[0.0244,24]}},"T":{"gun":{"default_overpass_1":[0.1695,214],"default_overpass_10":[-0.0411,202],"default_overpass_13":[-0.0627,186],"default_overpass_14":[-0.0248,190],"default_overpass_15":[0.056,175],"default_overpass_16":[-0.0103,179],"default_overpass_17":[0.0492,183],"default_overpass_18":[-0.0481,164],"default_overpass_19":[0.016,192],"default_overpass_2":[-0.0327,192],"default_overpass_20":[0.0032,173],"default_overpass_21":[-0.1233,198],"default_overpass_22":[-0.0034,163],"default_overpass_25":[0.0244,202],"default_overpass_26":[0.0249,172],"default_overpass_27":[-0.0346,183],"default_overpass_28":[0.021,168],"default_overpass_29":[0.0354,203],"default_overpass_3":[0.0737,193],"default_overpass_30":[-0.0252,168],"default_overpass_31":[-0.1083,165],"default_overpass_32":[-0.0305,184],"default_overpass_33":[0.0109,192],"default_overpass_34":[0.0095,190],"default_overpass_4":[-0.0617,189],"default_overpass_5":[-0.0177,190],"default_overpass_6":[0.0894,185],"default_overpass_7":[-0.1637,188],"default_overpass_8":[0.0888,166],"default_overpass_9":[0.0938,170]},"low":{"default_overpass_1":[0.0267,24],"default_overpass_10":[-0.0466,17],"default_overpass_13":[-0.0103,21],"default_overpass_14":[0.0467,18],"default_overpass_15":[-0.0024,19],"default_overpass_16":[-0.0068,19],"default_overpass_17":[0.0089,20],"default_overpass_18":[-0.0137,19],"default_overpass_19":[-0.0435,25],"default_overpass_2":[0.0069,22],"default_overpass_20":[-0.0066,23],"default_overpass_21":[-0.0342,26],"default_overpass_22":[0.0143,24],"default_overpass_25":[0.0066,24],"default_overpass_26":[0.0311,26],"default_overpass_27":[-0.044,22],"default_overpass_28":[0.0031,16],"default_overpass_29":[0.0069,22],"default_overpass_3":[-0.0118,17],"default_overpass_30":[0.0131,19],"default_overpass_31":[0.0125,15],"default_overpass_32":[0.004,20],"default_overpass_33":[0.0382,19],"default_overpass_34":[-0.0133,23],"default_overpass_4":[-0.0289,20],"default_overpass_5":[-0.0009,19],"default_overpass_6":[0.0203,22],"default_overpass_7":[-0.0064,29],"default_overpass_8":[0.0421,22],"default_overpass_9":[0.0264,22]},"pistol":{"default_overpass_1":[0.0478,14],"default_overpass_10":[-0.006,16],"default_overpass_13":[-0.0673,12],"default_overpass_14":[0.047,22],"default_overpass_15":[-0.0469,24],"default_overpass_16":[-0.0388,18],"default_overpass_17":[0.0549,23],"default_overpass_18":[-0.0629,19],"default_overpass_19":[-0.0558,13],"default_overpass_2":[-0.0194,20],"default_overpass_20":[-0.006,16],"default_overpass_21":[0.0313,24],"default_overpass_22":[-0.0042,29],"default_overpass_25":[0.0306,20],"default_overpass_26":[0.0647,18],"default_overpass_27":[0.047,22],"default_overpass_28":[-0.0238,16],"default_overpass_29":[0.0129,18],"default_overpass_3":[0.0632,22],"default_overpass_30":[-0.0028,20],"default_overpass_31":[-0.0312,24],"default_overpass_32":[-0.0653,27],"default_overpass_33":[0.0293,14],"default_overpass_34":[0.0288,12],"default_overpass_4":[-0.0497,22],"default_overpass_5":[0.0073,23],"default_overpass_6":[0.0384,11],"default_overpass_7":[-0.0086,23],"default_overpass_8":[0.0625,24],"default_overpass_9":[-0.0459,19]}}}}
# END PRIORS


# ---------------------------------------------------------------- static data (catalog, not engine state)

@lru_cache(maxsize=1)
def _tactics():
    return json.loads((_DATA / 'tactics.json').read_text(encoding='utf-8'))


@lru_cache(maxsize=1)
def _items():
    return json.loads((_DATA / 'items.json').read_text(encoding='utf-8'))


@lru_cache(maxsize=16)
def _sites(map_id):
    mj = json.loads((_DATA / 'maps' / f'{map_id}.json').read_text(encoding='utf-8'))
    pts = {}
    for tp in mj['tactical']['T']:
        if tp.get('alert') == 'PlantSite' and tp.get('site') in ('A', 'B'):
            pts.setdefault(tp['site'], []).append(tp['p'])
    return {k: (sum(p[0] for p in v) / len(v), sum(p[1] for p in v) / len(v)) for k, v in pts.items()}


def _lean(map_id, x, y):
    s = _sites(map_id)
    da = math.hypot(x - s['A'][0], y - s['A'][1]); db = math.hypot(x - s['B'][0], y - s['B'][1])
    return (db - da) / max(1e-6, da + db)


def _mean(xs, default=0.5):
    xs = list(xs)
    return sum(xs) / len(xs) if xs else default


@lru_cache(maxsize=16)
def tactic_features(map_id):
    """{tid: {side, buys, zero, wA, rush, push}} from the original rule lists (spec/teamai.md §6).

    T  wA   : probability the execute goes to A (early rushA/B, mid splitA/B/fakeA/B, late engageA/B/groupTogether,
              rules of a list are picked uniformly), rush: chance of an immediate rush.
    CT wA   : share of the set-up on A (customStartPoints by their lean to the A/B bomb site, toA/toB start
              points, mid stackA/stackB), push: early aggressive / push rules.
    """
    out = {}
    for t in _tactics():
        if t['map'] != map_id:
            continue
        side = 'T' if t['teamSide'] == 0 else 'CT'
        rules = {k: list(t.get(k) or []) for k in ('startPoints', 'basicRules', 'earlyTimingRules', 'midTimingRules', 'lateTimingRules')}
        zero = any(r.endswith('_zeroBuy') for r in rules['basicRules'])
        buys = [BUYS[b] for b in t.get('buyTypes', [])]
        if side == 'T':
            early = rules['earlyTimingRules']
            p_ra = early.count('early_t_rushA') / len(early) if early else 0.0
            p_rb = early.count('early_t_rushB') / len(early) if early else 0.0
            mid = rules['midTimingRules']
            q_a = sum(r in ('mid_t_splitA', 'mid_t_fakeA') for r in mid) / len(mid) if mid else 0.0
            q_b = sum(r in ('mid_t_splitB', 'mid_t_fakeB') for r in mid) / len(mid) if mid else 0.0
            late = rules['lateTimingRules']
            la = _mean([1.0 if r == 'late_t_engageA' else 0.0 if r == 'late_t_engageB' else 0.5 for r in late]) if late else 0.5
            sp = rules['startPoints']
            if 'toA' in sp and 'toB' not in sp:
                la = 0.5 * la + 0.5
            elif 'toB' in sp and 'toA' not in sp:
                la = 0.5 * la
            wa = p_ra + (1 - p_ra - p_rb) * (q_a + (1 - q_a - q_b) * la)
            out[t['id']] = {'side': side, 'buys': buys, 'zero': zero, 'wA': round(wa, 3), 'rush': round(p_ra + p_rb, 3), 'push': False}
        else:
            na = nb = 0.0
            if 'customStart' in rules['startPoints'] and t.get('customStartPoints'):
                for p in t['customStartPoints']:
                    lv = _lean(map_id, p[0], p[1])
                    na += lv > 0.25
                    nb += lv < -0.25
            elif 'toA' in rules['startPoints'] or 'toB' in rules['startPoints']:
                na = 5.0 * ('toA' in rules['startPoints'])
                nb = 5.0 * ('toB' in rules['startPoints'])
            wa = (na + 0.5) / (na + nb + 1.0)
            mid = rules['midTimingRules']
            if mid:
                sa = mid.count('mid_ct_stackA') / len(mid); sb = mid.count('mid_ct_stackB') / len(mid)
                wa = wa * (1 - sa - sb) + sa
            push = any(r in ('early_ct_agressivePush', 'early_ct_pushPositions') for r in rules['earlyTimingRules'])
            out[t['id']] = {'side': side, 'buys': buys, 'zero': zero, 'wA': round(wa, 3), 'rush': 0.0, 'push': push}
    return out


def _bonus_of(weapon):
    it = _items().get(weapon or '')
    return int(it.get('bonus', 0)) if it else 0


def _wclass(weapon):
    it = _items().get(weapon or '')
    if not it:
        return None
    t = it.get('type')
    if weapon == 'awp' or (t in ('Rifle', 'Scoped') and it.get('cost', 0) >= 1700 and weapon not in ('negev', 'm249', 'ssg08')):
        return 'gun'
    if t in ('Rifle', 'Scoped'):
        return 'smg'
    if t == 'Pistol':
        return 'pistol'
    return None


# ---------------------------------------------------------------- memory

def new_memory(team, map_id, seed):
    """Fresh coach memory for `team` on one map.  `seed` = the match/map seed string (coach RNG is derived from it)."""
    return {'v': MEMORY_VERSION, 'coach': COACH_VERSION, 'team': int(team), 'map': map_id, 'seed': str(seed),
            'rounds': 0,
            'arms': {},                                           # tid -> [wins, plays] (this map)
            'site': {'T': {'A': [0, 0], 'B': [0, 0]}, 'CT': {'A': [0, 0], 'B': [0, 0]}},   # our results by site
            'opp_ct': {'def_A': 2.0, 'def_B': 2.0, 'n_A': 0, 'n_B': 0},                    # defenders met per site
            'opp_t': {'pA': 0.5, 'rush': 0.3, 'n': 0},                                      # where/how fast Ts hit
            'deaths': {'T': {'A': 0, 'B': 0, 'mid': 0}, 'CT': {'A': 0, 'B': 0, 'mid': 0}},
            'opp_econ': {'money': 800.0, 'lb': 1, 'equip': 0.0, 'last_class': 'pistol'},
            'recent': [],                                          # last tactic ids (anti-repeat)
            'pending': None}                                       # decision of the round being played


def _rng(memory, rnd, salt):
    h = hashlib.sha256(f"coach|{memory['seed']}|{memory['map']}|{memory['team']}|{rnd}|{salt}".encode('utf-8')).digest()
    return random.Random(int.from_bytes(h[:8], 'big'))


# ---------------------------------------------------------------- opponent economy (public information only)

def _opp_half_reset(memory, rnd):
    oe = memory['opp_econ']
    oe.update(money=800.0 if rnd <= 2 * H else 10000.0, lb=1, equip=0.0, last_class='pistol')


def predict_opp_buy(memory, view):
    """Opponent's probable buy class next round: 'pistol', 'gun', 'semi', 'force' or 'eco'."""
    if view.get('pistol'):
        return 'pistol'
    oe = memory['opp_econ']
    total = 5 * oe['money'] + oe['equip']
    if view.get('half_start') and view['round'] > 2 * H:
        return 'gun'
    if total >= 25000:
        return 'gun'
    if total >= 17500:
        return 'semi'
    if view.get('half_last') or view.get('decisive_opp'):
        return 'force'
    if total >= 15000 and view.get('last_won') is False:
        return 'semi'
    return 'eco'


def _update_opp_econ(memory, obs):
    oe = memory['opp_econ']
    me = obs['team']
    opp_side = 'CT' if obs['side'] == 'T' else 'T'
    # evidence of what they bought: weapons in their hands (kill feed by them, seen weapons)
    weapons = {}
    for k in obs['kills']:
        if k.get('actor') and int(k['actor'].split(':')[0]) != me:
            weapons.setdefault(k['actor'], set()).add(k.get('weapon'))
    for s in obs['seen']:
        weapons.setdefault(s['aid'], set()).add(s.get('weapon'))
    classes = [max((_wclass(w) or 'pistol' for w in ws), key=('pistol', 'smg', 'gun').index) for ws in weapons.values()]
    guns = sum(c == 'gun' for c in classes); smgs = sum(c == 'smg' for c in classes)
    seen_n = max(1, len(classes))
    rnd = obs['round']
    if rnd in (1, H + 1):
        cls = 'pistol'
    elif guns >= max(2, 0.6 * seen_n):
        cls = 'gun'
    elif guns + smgs >= 2:
        cls = 'force'
    else:
        cls = 'eco'
    m = oe['money']
    carried = oe['equip'] / 5.0
    if cls == 'pistol':
        spend = min(m, 650.0)
    elif cls == 'gun':
        spend = min(m, max(0.0, GUN_SPEND[opp_side] - carried))
    elif cls == 'force':
        spend = max(0.0, m - 300.0)
    else:
        spend = min(max(0.0, m - 1650.0), 700.0)
    m -= spend
    # in-round rewards: kill feed bonuses, plant / defuse
    for k in obs['kills']:
        if k.get('actor') and int(k['actor'].split(':')[0]) != me and int(k['target'].split(':')[0]) == me and not k.get('post'):
            m += _bonus_of(k.get('weapon')) / 5.0
    if obs['plant'] and opp_side == 'T':
        m += 300 / 5.0
    if obs['defuse_t'] is not None and opp_side == 'CT':
        m += 300 / 5.0
    won = not obs['won']
    res = obs['result']
    dead_t = (5 - obs['alive_end'][1]) if opp_side == 'T' else (5 - obs['alive_end'][0])
    if won:
        m += 3250 + (250 if res in ('BombExploded', 'AttackKilledAllBombExploaded', 'AttackKilledAllBombExploaded') and opp_side == 'T' else 0) \
            + (250 if res == 'BombDefused' else 0) + (50 * dead_t if opp_side == 'CT' else 0)
        oe['lb'] = max(0, oe['lb'] - 1)
    else:
        bonus = 1400 + 500 * oe['lb']
        if res == 'BombDefused' and opp_side == 'T':
            bonus += 600
        if res == 'TimeUp' and opp_side == 'T':
            bonus *= (5 - obs['alive_end'][1]) / 5.0       # surviving Ts get nothing on time-out
        m += bonus + (50 * dead_t if opp_side == 'CT' else 0)
        oe['lb'] = min(4, oe['lb'] + 1)
    oe['money'] = max(0.0, min(16000.0, m))
    alive = obs['alive_end'][1]
    oe['equip'] = alive * {'gun': 3700.0, 'force': 2000.0, 'eco': 600.0, 'pistol': 400.0}[cls]
    oe['last_class'] = cls


# ---------------------------------------------------------------- observation -> memory

def observe(memory, obs):
    """Update the memory with the legal observation of the round just played (observation.observe_round)."""
    if obs.get('team') != memory['team']:
        raise ValueError('observation of another team')
    me_side = obs['side']
    pend = memory.get('pending') or {}
    tid = pend.get('tactic_id') or obs['own'].get('tactic')
    won = bool(obs['won'])
    if tid:
        a = memory['arms'].setdefault(tid, [0, 0])
        a[0] += int(won); a[1] += 1
    feats = tactic_features(memory['map'])
    # ---- our result per site
    site = None
    if obs['plant']:
        site = obs['plant']['site']
    elif tid in feats:
        wa = feats[tid]['wA']
        site = 'A' if wa >= 0.65 else 'B' if wa <= 0.35 else None
    if me_side == 'CT':
        site = (obs['plant'] or {}).get('site') or _t_target(obs)
    if site in ('A', 'B'):
        s = memory['site'][me_side][site]
        s[0] += int(won); s[1] += 1
    for d in obs['deaths']:
        memory['deaths'][me_side][d['zone']] = memory['deaths'][me_side].get(d['zone'], 0) + 1
    # ---- opponent model
    if me_side == 'T':
        oc = memory['opp_ct']
        stop = obs['plant']['t'] if obs['plant'] else obs['duration']
        for z in ('A', 'B'):
            reached = obs['own'].get('zones', {}).get(z)
            if reached is None or reached > stop:
                continue
            aids = {s['aid'] for s in obs['seen'] if s['zone'] == z and s['t'] <= stop}
            killers = {d['killer'] for d in obs['deaths'] if d['zone'] == z and d['t'] <= stop and d.get('killer')}
            heard = sum(1 for h in obs['heard'] if h['zone'] == z and h['t'] <= stop)
            n = len(aids | killers)
            if heard and not n:
                n = 1
            oc['def_' + z] = (1 - EWMA) * oc['def_' + z] + EWMA * n
            oc['n_' + z] += 1
    else:
        ot = memory['opp_t']
        tgt = (obs['plant'] or {}).get('site') or _t_target(obs)
        if tgt in ('A', 'B'):
            ot['pA'] = (1 - EWMA) * ot['pA'] + EWMA * (1.0 if tgt == 'A' else 0.0)
            ot['n'] += 1
        first = _first_site_contact(obs)
        if first is not None:
            ot['rush'] = (1 - EWMA) * ot['rush'] + EWMA * (1.0 if first < RUSH_TIME else 0.0)
    _update_opp_econ(memory, obs)
    if me_side == 'CT' and memory['map'] in CT_LEAN_MAPS and memory['opp_econ']['last_class'] == 'gun':
        tgt = (obs['plant'] or {}).get('site') or _t_target(obs)
        if tgt in ('A', 'B'):
            memory.setdefault('lean', []).append((_half(obs['round']), tgt))      # ctlean: public site, this half
    memory['recent'] = (memory['recent'] + [tid])[-6:] if tid else memory['recent']
    memory['rounds'] += 1
    memory['pending'] = None
    return memory


def _t_target(obs):
    """Site the attackers went for when no bomb was planted: where they were seen / heard / killed us late."""
    score = {'A': 0.0, 'B': 0.0}
    for s in obs['seen']:
        if s['zone'] in score:
            score[s['zone']] += 1.0
    for h in obs['heard']:
        if h['zone'] in score:
            score[h['zone']] += 0.5
    for d in obs['deaths']:
        z = d.get('kzone') or d['zone']
        if z in score:
            score[z] += 1.0
    if score['A'] == score['B']:
        return None
    return 'A' if score['A'] > score['B'] else 'B'


def _first_site_contact(obs):
    ts = [s['t'] for s in obs['seen'] if s['zone'] in ('A', 'B')] + [h['t'] for h in obs['heard'] if h['zone'] in ('A', 'B')]
    if obs['plant']:
        ts.append(obs['plant']['t'])
    return min(ts) if ts else None


# ---------------------------------------------------------------- decisions

def buy_decision(memory, view):
    """(buy type, hard_save, reason) from the pre-round view and the opponent-economy estimate."""
    if view.get('pistol'):
        return 'Pistol', False, '手枪局'
    rec = view['recommended']
    total = view['team_money'] + view['equip_value']
    money = view['team_money']
    opp = predict_opp_buy(memory, view)
    me, them = view['score']
    must_win = view.get('decisive_me') or view.get('half_last')
    if view.get('overtime') and view.get('half_start'):
        return 'FullBuy', False, '加时开局全装'
    if total >= 25000:
        return 'FullBuy', False, '资金充足全装'
    if must_win:
        return ('FullBuy' if total >= 20000 else 'Force'), False, '决胜/半场末回合，全力起'
    if total >= 17500:
        if opp == 'eco':
            return 'SemiBuy', False, '对手经济局，半起反经济'
        return rec if rec in ('SemiBuy', 'FullBuy') else 'SemiBuy', False, '原版推荐'
    # low money: save or force?
    lb = view.get('lose_bonus_paid', 1)
    income_loss = 5 * (1400 + 500 * min(4, max(0, view.get('lose_bonus', lb))))
    if opp == 'eco' and money >= 9000:
        return 'Force', False, '双方都穷，对手经济局时强起'
    if total >= 15000 and view.get('last_won'):
        return 'SemiBuy', False, '赢下上回合，补半起'
    # does a normal eco (keep 1650 each) already reach a full buy next round?  else hard save if that reaches it
    eco_keep = min(money, 5 * 1650) + (money - min(money, 5 * 1650)) * 0.6
    if eco_keep + view['equip_value'] + income_loss >= 25000:
        return 'Eco', False, '经济局，下回合可全装'
    if money + view['equip_value'] + income_loss >= 25000:
        return 'Eco', True, '保枪（全队不买）以保证下回合全装'
    if them >= H - 1 and me < them:
        return 'Force', False, '对手临近赛点，强起'
    return 'Eco', False, '经济局'


def _bucket(buy):
    return 'pistol' if buy == 'Pistol' else ('gun' if buy in ('FullBuy', 'SemiBuy') else 'low')


# 2026-11-17 (user): on gun rounds the CT does not gamble a site; at most it leans A or B (3-2) or plays balanced,
# because real T sides gather information before choosing a site.  The stack tactics are measured, not read from the
# tactic definitions: under the live rules (phase-3 positioning gives each site a fixed holder) these CT tactics put
# >= 4 CTs on / watching one site, or leave a site empty while >= 2 are on the other, at 15 s or at 35 s (before any
# kill or plant) in at least half of their gun rounds (tools_ctstack/ctmeas2.py: 1565 rounds, every CT tactic of every
# map).  Set CT_NO_STACK_BUYS = () to roll back.
CT_NO_STACK_BUYS = ('FullBuy', 'SemiBuy')
# PROTO_CTPOS ctlean (opt-in per map): the CT leans 2+ on the site the opponent keeps hitting this half (public site of
# each opponent gun round), choosing only among the non-stack tactics that plan >= 2 CTs there.  () = off.
CT_LEAN_MAPS = ('anubis', 'dust')
CT_LEAN_MIN = 3            # opponent gun rounds this half with a known target site, at least
CT_LEAN_SHARE = 2.0 / 3.0  # share of them on the same site
CT_LEAN_TABLE = {"anubis": {"default_anubis_47": [1, 3], "default_anubis_48": [2, 1], "default_anubis_49": [2, 2], "default_anubis_50": [1, 3], "default_anubis_51": [1, 2], "default_anubis_52": [1, 2], "default_anubis_53": [2, 2], "default_anubis_54": [1, 2], "default_anubis_56": [1, 3], "default_anubis_61": [1, 3], "default_anubis_62": [1, 2], "default_anubis_63": [3, 2], "default_anubis_66": [1, 2], "default_anubis_68": [2, 2], "default_anubis_69": [1, 2], "default_anubis_72": [1, 2], "default_anubis_73": [1, 2], "default_anubis_74": [1, 2], "default_anubis_76": [1, 2], "default_anubis_77": [1, 2], "default_anubis_78": [2, 2], "default_anubis_80": [1, 1], "default_anubis_81": [1, 1]}, "dust": {"default_dust_37": [2, 1], "default_dust_38": [2, 1], "default_dust_39": [2, 1], "default_dust_40": [2, 3], "default_dust_42": [2, 1], "default_dust_43": [2, 2], "default_dust_44": [2, 1], "default_dust_46": [2, 2], "default_dust_50": [2, 3], "default_dust_52": [3, 1], "default_dust_53": [2, 1], "default_dust_55": [2, 1], "default_dust_57": [2, 2], "default_dust_58": [3, 1], "default_dust_61": [1, 1], "default_dust_62": [1, 2], "default_dust_63": [1, 2], "default_dust_64": [2, 2], "default_dust_65": [1, 1], "default_dust_66": [2, 1], "default_dust_70": [4, 1]}}   # {map: {tactic: [CTs planned at A, at B]}}
CT_STACK_TACTICS = frozenset(["default_ancient_45", "default_ancient_49", "default_ancient_54", "default_ancient_56", "default_ancient_67", "default_ancient_70", "default_anubis_55", "default_anubis_59", "default_anubis_64", "default_anubis_65", "default_anubis_67", "default_anubis_79", "default_anubis_82", "default_dust_41", "default_dust_45", "default_dust_49", "default_dust_51", "default_dust_54", "default_dust_56", "default_dust_67", "default_dust_69", "default_dust_70", "default_inferno_45", "default_inferno_54", "default_inferno_56", "default_inferno_67", "default_inferno_69", "default_inferno_70", "default_mirage_43", "default_mirage_45", "default_mirage_56", "default_mirage_67", "default_mirage_70", "default_nuke_38", "default_nuke_54", "default_nuke_56", "default_nuke_61", "default_nuke_63", "default_nuke_67", "default_overpass_42", "default_overpass_45", "default_overpass_54", "default_overpass_56", "default_overpass_67", "default_overpass_68"])


def _no_stack(feats, cands, side, buy):
    if side != 'CT' or buy not in CT_NO_STACK_BUYS:
        return cands
    keep = [tid for tid in cands if tid not in CT_STACK_TACTICS]
    return keep or cands                                  # never leave the coach without a tactic


def _half(rnd):
    return (rnd - 1) // H if rnd <= 2 * H else 2 + (rnd - 2 * H - 1) // 3


def _ct_lean(memory, view, cands):
    """ctlean: limit the CT candidates to those planning >= 2 CTs at the site the opponent hit in >= CT_LEAN_SHARE of
    its >= CT_LEAN_MIN gun rounds of this half (never empty: unchanged if no candidate qualifies)."""
    h = _half(view['round'])
    hist = [s for hh, s in memory.get('lean', []) if hh == h]
    if len(hist) < CT_LEAN_MIN:
        return cands
    tab = CT_LEAN_TABLE.get(memory['map'], {})
    for i, X in enumerate(('A', 'B')):
        if hist.count(X) >= CT_LEAN_SHARE * len(hist):
            keep = [t for t in cands if tab.get(t, (0, 0))[i] >= 2]
            return keep or cands
    return cands


def choose_tactic(memory, view, buy, hard_save, rng):
    feats = tactic_features(memory['map'])
    side = view['side']
    cands = [tid for tid, f in feats.items() if f['side'] == side and f['zero'] == bool(hard_save)]
    cands = _no_stack(feats, cands, side, buy)
    if side == 'CT' and buy in CT_NO_STACK_BUYS and memory['map'] in CT_LEAN_MAPS:
        cands = _ct_lean(memory, view, cands)
    prior = TACTIC_PRIOR.get(memory['map'], {}).get(side, {}).get(_bucket(buy), {})
    ctx = context_bonus(memory, side)
    best, best_v, detail = None, -1.0, {}
    recent = memory.get('recent') or []
    for tid in sorted(cands):
        f = feats[tid]
        eff = prior.get(tid, [0.0, 0])[0]
        bonus = ctx(f)
        rep = 0
        for x in reversed(recent):
            if x != tid:
                break
            rep += 1
        mu = min(0.95, max(0.05, 0.5 + eff + bonus - REPEAT_PENALTY * rep))
        w, n = memory['arms'].get(tid, [0, 0])
        a = 1.0 + PRIOR_STRENGTH * mu + w
        b = 1.0 + PRIOR_STRENGTH * (1 - mu) + (n - w)
        v = rng.betavariate(a, b)
        detail[tid] = round(mu, 3)
        if v > best_v:
            best, best_v = tid, v
    return best, detail


def context_bonus(memory, side):
    """f(features) -> win-probability bonus from the opponent model and our per-site results."""
    if side == 'T':
        oc = memory['opp_ct']
        weak = max(-1.0, min(1.0, (oc['def_B'] - oc['def_A']) / 2.0))        # >0: A is weaker
        sa, sb = memory['site']['T']['A'], memory['site']['T']['B']
        own = _rate_diff(sa, sb)

        def f(feat):
            lean = 2 * (feat['wA'] - 0.5)
            return SITE_BONUS_T * lean * weak + OWN_SITE_BONUS * lean * own
        return f
    ot = memory['opp_t']
    pref = 2 * (ot['pA'] - 0.5) * min(1.0, ot['n'] / 3.0)                     # >0: they go A
    sa, sb = memory['site']['CT']['A'], memory['site']['CT']['B']
    own = _rate_diff(sa, sb)

    def f(feat):
        lean = 2 * (feat['wA'] - 0.5)
        # stack where they come; if we keep losing on one site, reinforce it
        return SITE_BONUS_CT * lean * pref - OWN_SITE_BONUS * lean * own
    return f


def _rate_diff(sa, sb):
    """Shrunk win-rate difference A - B of our own results (in -1..1)."""
    ra = (sa[0] + 2) / (sa[1] + 4); rb = (sb[0] + 2) / (sb[1] + 4)
    return max(-1.0, min(1.0, 2 * (ra - rb)))


def decide(memory, view):
    """Order for the coming round: {"buy", "tactic_id", "hard_save", "reason"}; also stored in memory['pending']."""
    if view.get('team') != memory['team']:
        raise ValueError('view of another team')
    rnd = view['round']
    if view.get('half_start'):
        _opp_half_reset(memory, rnd)
    rng = _rng(memory, rnd, 'decide')
    buy, hard_save, why = buy_decision(memory, view)
    tid, detail = choose_tactic(memory, view, buy, hard_save, rng)
    f = tactic_features(memory['map']).get(tid, {})
    out = {'buy': buy, 'tactic_id': tid, 'hard_save': hard_save,
           'reason': {'buy': why, 'opp_buy': predict_opp_buy(memory, view), 'site_lean': f.get('wA'),
                      'mu': detail.get(tid), 'opp_ct': dict(memory['opp_ct']), 'opp_t': dict(memory['opp_t'])}}
    memory['pending'] = {'round': rnd, 'tactic_id': tid, 'buy': buy}
    return out


def order(decision):
    """Engine order entry (emsim play_round orders[i])."""
    return {'buy': decision['buy'], 'tactic': decision['tactic_id']}


BUY_ZH = {'Pistol': '手枪局', 'FullBuy': '全装', 'SemiBuy': '半起', 'Force': '强起', 'Eco': '经济局'}
OPP_BUY_ZH = {'pistol': '手枪局', 'gun': '长枪局', 'semi': '半起', 'force': '强起', 'eco': '经济局'}


def explain(decision, tactic_name=None):
    """One-line Chinese reason for the manager's own page (never shown to the opponent or spectators)."""
    r = decision.get('reason') or {}
    lean = r.get('site_lean')
    side_txt = '' if lean is None else ('，偏 A' if lean >= 0.65 else '，偏 B' if lean <= 0.35 else '，两点兼顾')
    tac = tactic_name or decision.get('tactic_id')
    return (f"智能托管：{BUY_ZH.get(decision['buy'], decision['buy'])}（{r.get('buy', '')}；估计对手{OPP_BUY_ZH.get(r.get('opp_buy'), '未知')}）"
            f"，战术 {tac}{side_txt}。")
