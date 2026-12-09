
var groupsList = [
	["/static/images/face/identemotion2.png", "Le parent"],
	["/static/images/face/parleadulte.png", "La figure fraternelle"],
	["/static/images/face/questionne.png", "Le compagnon"],
	["/static/images/face/nowords.png", "La figure d'autorité"],
	["/static/images/face/ecrit.png", "Le soignant"],
	["/static/images/face/reacjeux2.png", "Le protecteur"],
	["/static/images/face/ouch.png", "L'adversaire"],
	["/static/images/face/defend2.png", "Le personnage vulnérable"],
	["/static/images/face/ghghgh.png", "Le personnage magique"],
	["/static/images/face/stars.png", "Le double de soi"],
	["/static/images/face/wink.png", "Le médiateur"],
	["/static/images/face/happy.png", "Le robot / l'être différent"],
]

var infoList = [
	["/static/images/arrow/bleu1.png", ""],
	["/static/images/arrow/bleu2.png", ""],
	["/static/images/arrow/orange.png", ""],
	["/static/images/arrow/ah.png", ""],
	["/static/images/arrow/vert1.png", ""],
	["/static/images/arrow/rouge.png", ""],
	["/static/images/arrow/vert2.png", ""],
	["/static/images/arrow/peau.png", ""],
	["/static/images/arrow/basgauche.png", ""],
	["/static/images/arrow/jaune.png", ""],
	["/static/images/arrow/gaucheplume.png", ""],
	["/static/images/arrow/bleu1.png", ""],
]

var textList = [
	["", "Le parent"],
	["", "La figure fraternelle"],
	["", "Le compagnon"],
	["", "La figure d'autorité"],
	["", "Le soignant"],
	["", "Le protecteur"],
	["", "L'adversaire"],
	["", "Le personnage vulnérable"],
	["", "Le personnage magique"],
	["", "Le double de soi"],
	["", "Le médiateur"],
	["", "Le robot / l'être différent"],
]

var commandsList = [

	["#C09BF5", [["Qu'est-ce qui t'arrive ?", "v01_01", 0],
	["Je me suis fait du souci pour toi.", "v01_02", 0],
	["Tu veux que je reste près de toi ?", "v01_03", 0],
	["Je suis là si tu as besoin de moi.", "v01_04", 0],
	["Je pensais que c'était mieux pour toi.", "v01_05", 0],
	["Je ne comprends pas toujours ce que tu veux.", "v01_06", 0],
	["J'ai du mal à te laisser faire les choses sans moi.", "v01_07", 0],
	["Je ne suis pas d'accord avec ta décision.", "v01_08", 0],
	["Il y a des règles que tu dois respecter.", "v01_09", 0],
	["J'aimerais que tu essaies par toi-même.", "v01_10", 0],
	["Peut-être que je ne t'ai pas assez écouté.", "v01_11", 0],
	["Qu'est-ce que tu aimerais que je fasse autrement ?", "v01_12", 0]]],

	["#5EEBF4", [["Tu veux qu'on fasse quelque chose ensemble ?", "v02_01", 0],
	["Pourquoi c'est toujours toi qui choisis ?", "v02_02", 0],
	["Moi aussi, j'aimerais avoir ça.", "v02_03", 0],
	["J'ai l'impression que tu as plus de choses que moi.", "v02_04", 0],
	["Tu pourrais me laisser une place ?", "v02_05", 0],
	["J'aimerais passer plus de temps avec toi.", "v02_06", 0],
	["J'ai envie d'avoir quelque chose rien qu'à moi.", "v02_07", 0],
	["Tu pourrais m'aider, pour une fois ?", "v02_08", 0],
	["Je n'ai pas envie de partager aujourd'hui.", "v02_09", 0],
	["J'aimerais que tu prennes ma défense.", "v02_10", 0],
	["Je n'ai plus envie qu'on se dispute.", "v02_11", 0],
	["Et si on échangeait nos places ?", "v02_12", 0]]],

	["#83A2FE", [["Tu veux qu'on passe un moment ensemble ?", "v03_01", 0],
	["Tu peux me raconter ce qui s'est passé.", "v03_02", 0],
	["Je peux rester avec toi si tu veux.", "v03_03", 0],
	["J'aurais aimé que tu me choisisses.", "v03_04", 0],
	["J'aimerais comprendre ce que tu ressens.", "v03_05", 0],
	["Tu préfères être seul aujourd'hui ?", "v03_06", 0],
	["J'aurais aimé que tu viennes avec moi.", "v03_07", 0],
	["Je ne suis pas toujours d'accord avec toi.", "v03_08", 0],
	["J'ai l'impression que quelque chose a changé entre nous.", "v03_09", 0],
	["Qu'est-ce que tu attends de moi ?", "v03_10", 0],
	["J'aimerais qu'on puisse se parler de nouveau.", "v03_11", 0],
	["Est-ce qu'on peut encore être amis après ce qui s'est passé ?", "v03_12", 0]]],

	["#C4BAD2", [["J'aimerais que tu m'expliques ce qui s'est passé.", "v04_01", 0],
	["Il y a des règles à respecter.", "v04_02", 0],
	["Je ne peux pas accepter ce que tu viens de faire.", "v04_03", 0],
	["J'aimerais connaître les raisons de ton comportement.", "v04_04", 0],
	["C'est à moi de prendre cette décision.", "v04_05", 0],
	["Tu dois attendre ton tour.", "v04_06", 0],
	["Qu'est-ce qui te semble juste dans cette situation ?", "v04_07", 0],
	["Je ne suis pas satisfait de ce qui vient de se passer.", "v04_08", 0],
	["Tu as le droit de te tromper.", "v04_09", 0],
	["Je reconnais les efforts que tu as faits.", "v04_10", 0],
	["Tu peux aussi remettre ma décision en question.", "v04_11", 0],
	["Et si, cette fois, c'était toi qui fixais les règles ?", "v04_12", 0]]],

	["#FFEE11", [["Comment te sens-tu aujourd'hui ?", "v05_01", 0],
	["Tu veux me raconter ce qui s'est passé ?", "v05_02", 0],
	["J'aimerais comprendre ce qui est difficile pour toi.", "v05_03", 0],
	["Tu n'as pas envie de participer aujourd'hui ?", "v05_04", 0],
	["Qu'est-ce qui te dérange dans cette situation ?", "v05_05", 0],
	["Tu peux me dire si tu n'es pas d'accord.", "v05_06", 0],
	["Je ne comprends pas encore ce dont tu as besoin.", "v05_07", 0],
	["Je dois aussi respecter certaines règles.", "v05_08", 0],
	["Tu voudrais que les choses se passent autrement ?", "v05_09", 0],
	["Qu'est-ce que tu aimerais que je comprenne ?", "v05_10", 0],
	["Tu veux que je reste avec toi un moment ?", "v05_11", 0],
	["Si tu étais à ma place, qu'est-ce que tu ferais ?", "v05_12", 0]]],

	["#F98443", [["Quelqu'un a besoin de mon aide ?", "v06_01", 0],
	["Dis-moi ce que je peux faire pour toi.", "v06_02", 0],
	["Je vais essayer de te protéger.", "v06_03", 0],
	["Je vais faire face à cet obstacle.", "v06_04", 0],
	["Tu veux que j'intervienne ?", "v06_05", 0],
	["Tu préfères que je t'aide ou que je te laisse agir ?", "v06_06", 0],
	["Même les héros ont parfois peur.", "v06_07", 0],
	["Je ne peux pas tout résoudre sans aide.", "v06_08", 0],
	["Je ne sais pas encore comment surmonter cet obstacle.", "v06_09", 0],
	["Et si nous affrontions cette difficulté ensemble ?", "v06_10", 0],
	["Peut-être que, cette fois, c'est moi qui ai besoin d'aide.", "v06_11", 0],
	["Et si c'était toi, le héros de cette histoire ?", "v06_12", 0]]],

	["#F5D39B", [["Je ne suis pas d'accord avec toi.", "v07_01", 0],
	["Je ne veux pas faire ce que tu me demandes.", "v07_02", 0],
	["Cette fois, c'est moi qui décide.", "v07_03", 0],
	["Je ne veux pas te laisser gagner.", "v07_04", 0],
	["Pourquoi est-ce toujours toi qui choisis ?", "v07_05", 0],
	["Je refuse de te laisser passer.", "v07_06", 0],
	["Moi aussi, je veux ce que tu veux.", "v07_07", 0],
	["Je n'ai pas envie de t'aider.", "v07_08", 0],
	["Je n'ai pas l'intention de changer d'avis.", "v07_09", 0],
	["J'ai mes propres raisons d'agir comme ça.", "v07_10", 0],
	["Peut-être que je ne veux plus être ton adversaire.", "v07_11", 0],
	["Et si nous arrêtions de nous battre ?", "v07_12", 0]]],

	["#9BE8C5", [["Je ne sais pas quoi faire.", "v08_01", 0],
	["Je ne sais pas comment sortir de cette situation.", "v08_02", 0],
	["J'ai peur.", "v08_03", 0],
	["Je ne sais pas à qui demander de l'aide.", "v08_04", 0],
	["J'aimerais pouvoir partir d'ici.", "v08_05", 0],
	["Je n'arrive pas à le faire sans aide.", "v08_06", 0],
	["J'aimerais que quelqu'un m'écoute.", "v08_07", 0],
	["Je ne sais pas comment dire ce que je ressens.", "v08_08", 0],
	["Tu pourrais rester avec moi un moment ?", "v08_09", 0],
	["Qu'est-ce que tu ferais à ma place ?", "v08_10", 0],
	["J'aimerais essayer, mais j'ai peur de me tromper.", "v08_11", 0],
	["Je crois que je peux essayer par moi-même maintenant.", "v08_12", 0]]],

	["#E8A0BF", [["Dans cette histoire, j'ai un pouvoir magique.", "v09_01", 0],
	["Quel pouvoir aimerais-tu avoir ?", "v09_02", 0],
	["Si tu pouvais faire un vœu dans cette histoire, lequel choisirais-tu ?", "v09_03", 0],
	["Que voudrais-tu transformer ?", "v09_04", 0],
	["Et si, dans notre histoire, nous pouvions voyager dans le temps ?", "v09_05", 0],
	["Imagine que cette porte mène vers un autre monde.", "v09_06", 0],
	["Que voudrais-tu faire apparaître dans notre histoire ?", "v09_07", 0],
	["Si tu pouvais changer une seule chose dans cette histoire, laquelle choisirais-tu ?", "v09_08", 0],
	["Même la magie ne peut pas tout résoudre.", "v09_09", 0],
	["Peut-être que mon pouvoir ne fonctionne plus.", "v09_10", 0],
	["Et si nous inventions une autre fin à cette histoire ?", "v09_11", 0],
	["Maintenant, c'est toi qui choisis ce qui va se passer.", "v09_12", 0]]],

	["#B5EAD7", [["Je ne sais pas ce que je dois faire.", "v10_01", 0],
	["J'aimerais que les autres me comprennent.", "v10_02", 0],
	["Je ne sais pas vraiment ce que je veux.", "v10_03", 0],
	["J'ai envie de dire quelque chose, mais je n'y arrive pas.", "v10_04", 0],
	["Je préférerais qu'on me laisse tranquille.", "v10_05", 0],
	["J'aimerais pouvoir décider par moi-même.", "v10_06", 0],
	["Je ne suis pas d'accord, mais je ne sais pas comment le dire.", "v10_07", 0],
	["J'ai peur de me tromper.", "v10_08", 0],
	["Une partie de moi a envie d'essayer, et une autre hésite.", "v10_09", 0],
	["J'aimerais que les choses se passent autrement.", "v10_10", 0],
	["Peut-être que je pourrais réagir différemment.", "v10_11", 0],
	["Cette fois, j'ai envie de faire un autre choix.", "v10_12", 0]]],

	["#FFB7B2", [["Qu'est-ce qui se passe entre vous ?", "v11_01", 0],
	["J'aimerais entendre ce que chacun a à dire.", "v11_02", 0],
	["Et toi, qu'est-ce que tu en penses ?", "v11_03", 0],
	["Vous ne semblez pas vouloir la même chose.", "v11_04", 0],
	["Est-ce que chacun pourrait expliquer son point de vue ?", "v11_05", 0],
	["Qu'est-ce que vous attendez l'un de l'autre ?", "v11_06", 0],
	["Je ne veux pas prendre parti.", "v11_07", 0],
	["Est-ce que quelqu'un aurait une autre idée ?", "v11_08", 0],
	["Et si vous échangiez vos places ?", "v11_09", 0],
	["Est-ce qu'on peut ne pas être d'accord sans se disputer ?", "v11_10", 0],
	["Je ne peux pas décider à votre place.", "v11_11", 0],
	["Comment voulez-vous que cette histoire continue ?", "v11_12", 0]]],

	["#A0C4FF", [["Bonjour, je suis un robot. Et toi, qui es-tu dans cette histoire ?", "v12_01", 0],
	["Je découvre le monde des humains.", "v12_02", 0],
	["Il y a des choses que je ne comprends pas.", "v12_03", 0],
	["Comment les humains font-ils pour devenir amis ?", "v12_04", 0],
	["Comment sait-on ce que quelqu'un ressent ?", "v12_05", 0],
	["Pourquoi les humains ne disent-ils pas toujours ce qu'ils pensent ?", "v12_06", 0],
	["Est-ce qu'on peut être différents et quand même être amis ?", "v12_07", 0],
	["Quelle place pourrait avoir un robot parmi les humains dans cette histoire ?", "v12_08", 0],
	["Je ne sais pas toujours comment je dois réagir.", "v12_09", 0],
	["Je ne fonctionne pas comme toi, mais nous avons peut-être des choses en commun.", "v12_10", 0],
	["Si tu étais un robot, comment voudrais-tu fonctionner ?", "v12_11", 0],
	["Dans cette histoire, qu'est-ce que je pourrais devenir ?", "v12_12", 0]]],
]

// icon position
var ellipseGroupList = [
	[14.9, 3.7],
	[10.2, 6],
	[5.2, 7.1],
	[-5.2, 7.1],
	[-10.2, 6],
	[-14.9, 3.7],
	[-14.9, -4.2],
	[-10.2, -6.5],
	[-5.2, -7.6],
	[5.2, -7.6],
	[10.2, -6.5],
	[14.9, -4.2],
]

// arrow position
var ellipseInfoList = [
	[19.8, 5],
	[14.7, 9.8],
	[7, 12.5],
	[-7.2, 12],
	[-11.5, 10.5],
	[-19.8, 6],
	[-19.8, -6],
	[-14.8, -9.5],
	[-6.3, -12.2],
	[7.2, -11.8],
	[13.3, -10.5],
	[19.8, -6],
]

// text position
var ellipseTextList = [
	[22.3, 9.0],
	[15.3, 12.8],
	[0, 14],
	[-7.7, 11.5],
	[-15.8, 12],
	[-25, 4.3],
	[-22.5, -8.8],
	[-14, -11.7],
	[-1.1, -15],
	[10.5, -12.3],
	[20.6, -9.7],
	[22.3, -6.8],
]

// button position
var ellipseCommandList = [
	[32.97, 6.16],
	[25.77, 14.07],
	[10.68, 17.74],
	[-10.68, 17.74],
	[-25.76, 14.06],
	[-32.97, 6.36],
	[-33.95, -4.76],
	[-26.89, -12.53],
	[-14.88, -17.74],
	[14.88, -17.74],
	[26.89, -12.53],
	[33.95, -4.76],
]

var currentVoice = localStorage.getItem('woz_theatre_voice') || '';
var theatreVoiceSets = {};

function setTheatreVoice(name) {
	currentVoice = name;
	localStorage.setItem('woz_theatre_voice', name);
	$('#theatre-voices button').each(function () {
		$(this).toggleClass('on', $(this).data('voice') === name);
	});
}

// Table des voix d'un bouton de groupe : par convention, la clé de
// ~/.woz_theatre_voices.json est le texte affiché pour ce groupe.
function theatreVoiceTable(group_id) {
	var label = (textList[group_id] && textList[group_id][1]) ||
		(groupsList[group_id] && groupsList[group_id][1]) || '';
	if (theatreVoiceSets[label]) return theatreVoiceSets[label];
	var wanted = label.toLowerCase().trim();
	for (var name in theatreVoiceSets) {
		if (name.toLowerCase().trim() === wanted) return theatreVoiceSets[name];
	}
	return {};
}

function renderTheatreVoices(group_id) {
	var panel = $('#theatre-voices').empty();
	var voices = Object.keys(theatreVoiceTable(group_id)).sort();

	if (voices.indexOf(currentVoice) < 0) currentVoice = '';
	[''].concat(voices).forEach(function (name) {
		$('<button type="button">')
			.text(name || 'origine')
			.data('voice', name)
			.on('click', function () { setTheatreVoice(name) })
			.appendTo(panel);
	});
	panel.show();
	setTheatreVoice(currentVoice);
}

function hideTheatreVoices() {
	$('#theatre-voices').hide();
}

function commandsVisible() {
	return $('.commands-list-element:visible').length > 0;
}

var origMakeCommands = window.makeCircularCommandList;
window.makeCircularCommandList = function (idWrapper, list, positions) {
	origMakeCommands(idWrapper, list, positions);
	$("." + idWrapper + "-element").each(function () {
		this.style.transform += " translate(-50%, -50%)";
	});
};

$(function () {
	$.getJSON(WOZ_BASE + '/woz_theatre_voices', function (data) {
		theatreVoiceSets = (data && typeof data === 'object' &&
			!Array.isArray(data)) ? data : {};
		hideTheatreVoices();
	});

	var origDblClick = window.groupButtonDblClick;
	window.groupButtonDblClick = function (placeholderId) {
		origDblClick(placeholderId);
		renderTheatreVoices(parseInt(placeholderId.split('-')[2], 10));
	};

	var origClick = window.groupButtonClick;
	window.groupButtonClick = function (placeholderId) {
		origClick(placeholderId);
		if (!commandsVisible()) hideTheatreVoices();
	};

	var origShowInfo = window.showInfo;
	window.showInfo = function () {
		origShowInfo();
		if (!commandsVisible()) hideTheatreVoices();
	};

	var origCommandClick = window.commandButtonClick;
	window.commandButtonClick = function (g_id, c_id) {
		if (busy) return;
		var command = commandsList[g_id][1][c_id];
		busy = true;
		$("#spinner-container").css('visibility', 'visible');
		setCommandListOpacity("50%");
		setTimeout(hideSpinner, command[2] * 1000);

		$.ajax({
			type: "POST",
			contentType: 'application/json; charset=utf-8',
			url: WOZ_BASE + "/woz",
			dataType: 'json',
			processData: false,
			data: JSON.stringify({
				speak_text: command[0],
				voice: window.currentVoice || '',
			}),
		}).done(function (data) { console.log(data); });
	};
});
