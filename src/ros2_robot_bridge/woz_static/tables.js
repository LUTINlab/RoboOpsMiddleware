var QUICK_MOVES = [
	['Debout', 'stand'],
	['Assis', 'sit'],
	['Accroupi', 'crouch'],
	['Saluer', 'wave'],
	['Applaudir', 'applause'],
	['Oui', 'nod'],
	['Non', 'shake_head'],
	['Arc', 'bow'],
	['Donner', 'give'],
	['Bras ouverts', 'arms_open'],
	['Content', 'happy_anim'],
	['Triste', 'sad_anim'],
	['Rire', 'laugh_anim'],
	['Peur', 'fear'],
	['Confus', 'confused_anim'],
	['Curieux', 'puzzled'],
	['Fort!', 'show_muscles'],
	['Fatigué', 'relaxation'],
	['Réfléchir', 'scratch_head'],
	['Danse', 'funny_dancer'],
	['Coucou', 'peekaboo'],
	['Câlin', 'love_you'],
	['Relax', 'relaxation'],
	['Avancer', 'walk_forward'],
	['Reculer', 'walk_backward'],
	['Stop Mouvement', 'stop'],
];

// Full motion list for the dropdown, grouped
var MOTION_OPTIONS = [
	{
		group: 'Postures', items: [
			['Debout', 'stand'],
			['Assis', 'sit'],
			['StandInit', 'standinit'],
			['Accroupi', 'crouch'],
		]
	},
	{
		group: 'Gestes courants', items: [
			['Saluer (wave)', 'wave'],
			['Applaudir', 'applause'],
			['Arc (bow)', 'bow'],
			['Oui (nod)', 'nod'],
			['Non', 'shake_head'],
			['Bras ouverts', 'arms_open'],
			['Donner', 'give'],
			['Pointer', 'point_forward'],
			['Gratter tête', 'scratch_head'],
			['Coucou', 'peekaboo'],
			['Câlin', 'love_you'],
			['Relax', 'relaxation'],
			['Fort!', 'show_muscles'],
			['Réfléchir', 'think'],
			['Écouter', 'listening_anim'],
			['Enthousiaste', 'enthusiastic_g'],
		]
	},
	{
		group: 'Émotions corps', items: [
			['Content', 'happy_anim'],
			['Triste', 'sad_anim'],
			['Rire', 'laugh_anim'],
			['Peur', 'fear'],
			['Confus', 'confused_anim'],
			['Curieux', 'puzzled'],
			['Fatigué', 'relaxation'],
			['Colère', 'angry_anim'],
			['Timide', 'shy_anim'],
			['Excité', 'excited_anim'],
			['Déçu', 'disappointed'],
			['Fier', 'proud'],
		]
	},
	{
		group: 'Danses / spectacle', items: [
			['Danse fun', 'funny_dancer'],
			['Air guitare', 'air_guitar'],
			['Robot', 'robot_dance'],
			['Zombie', 'zombie'],
			['Hélicoptère', 'helicopter'],
			['Kung fu', 'kung_fu'],
			['Six Seven', 'six_seven']
		]
	},
	{
		group: 'Marche', items: [
			['Avancer', 'walk_forward'],
			['Reculer', 'walk_backward'],
			['Gauche', 'walk_left'],
			['Droite', 'walk_right'],
			['Tourner gauche', 'turn_left'],
			['Tourner droite', 'turn_right'],
			['Stop', 'stop'],
		]
	},
];

var EMOTION_OPTIONS = [
	['Content (jaune)', 'happy'],
	['Triste (bleu)', 'sad'],
	['Colère (rouge)', 'angry'],
	['Neutre (blanc)', 'neutral'],
	['Surpris (cyan)', 'surprised'],
	['Peur (violet)', 'scared'],
	['Excité (orange)', 'excited'],
];

var LED_GROUPS = [
	['Yeux', 'eyes'],
	['Yeux gauche', 'left_eye'],
	['Yeux droit', 'right_eye'],
	['Oreilles', 'ears'],
	['Oreille gauche', 'left_ear'],
	['Oreille droite', 'right_ear'],
	['Poitrine', 'chest'],
	['Pieds', 'feet'],
	['Tout', 'all'],
];
