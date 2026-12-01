// vocal.js — Voice input via MediaRecorder + server-side Whisper transcription

var VOICE_COMMANDS = [
	// Postures
	{ words: ['debout', 'lève-toi', 'leve toi', 'mets-toi debout', 'stand', 'debout les damnés de la terre'], motion: 'stand' },
	{ words: ['assis', 'assieds-toi', 'sit', 'pose-toi'], motion: 'sit' },
	{ words: ['accroupi', 'baisse-toi', 'crouch'], motion: 'crouch' },
	// Gestes
	{ words: ['salue', 'bonjour', 'coucou', 'salut', 'wave', 'dis bonjour'], motion: 'wave' },
	{ words: ['applaudis', 'bravo', 'clap'], motion: 'applause' },
	{ words: ['oui', 'acquiesce', 'hoche la tête', 'nod'], motion: 'nod' },
	{ words: ['non', 'secoue la tête', 'shake'], motion: 'shake_head' },
	{ words: ['révérence', 'incline-toi', 'bow', 'arc'], motion: 'bow' },
	{ words: ['bras ouverts', 'ouvre les bras', 'arms open'], motion: 'arms_open' },
	{ words: ['donne', 'tends la main', 'give'], motion: 'give' },
	{ words: ['pointe', 'montre', 'point'], motion: 'point_forward' },
	{ words: ['muscle', 'fort', 'muscles'], motion: 'show_muscles' },
	{ words: ['câlin', 'love you', 'calin'], motion: 'love_you' },
	// Émotions corps
	{ words: ['content', 'heureux', 'joyeux', 'happy'], motion: 'happy_anim' },
	{ words: ['triste', 'sad', 'pleure'], motion: 'sad_anim' },
	{ words: ['ris', 'rire', 'laugh', 'haha'], motion: 'laugh_anim' },
	{ words: ['peur', 'scared', 'effrayé', 'fear'], motion: 'fear' },
	{ words: ['confus', 'confused', 'perdu'], motion: 'confused_anim' },
	{ words: ['timide', 'shy'], motion: 'shy_anim' },
	{ words: ['excité', 'excited'], motion: 'excited_anim' },
	{ words: ['colère', 'angry', 'fâché'], motion: 'angry_anim' },
	{ words: ['réfléchis', 'pense', 'think'], motion: 'think' },
	// Danse
	{ words: ['danse', 'dance', 'bouge'], motion: 'funny_dancer' },
	{ words: ['guitare', 'guitar'], motion: 'air_guitar' },
	{ words: ['robot dance', 'danse robot'], motion: 'robot_dance' },
	{ words: ['zombie'], motion: 'zombie' },
	{ words: ['kung fu', 'kungfu'], motion: 'kung_fu' },
	// Marche
	{ words: ['avance', 'avancer', 'en avant', 'forward', 'marche'], motion: 'walk_forward' },
	{ words: ['recule', 'reculer', 'en arrière', 'backward'], motion: 'walk_backward' },
	{ words: ['à gauche', 'va à gauche', 'gauche', 'left'], motion: 'walk_left' },
	{ words: ['à droite', 'va à droite', 'droite', 'right'], motion: 'walk_right' },
	{ words: ['tourne gauche', 'turn left'], motion: 'turn_left' },
	{ words: ['tourne droite', 'turn right'], motion: 'turn_right' },
	{ words: ['stop', 'arrête', 'arrête-toi', 'halte', 'immobile'], motion: 'stop' },
	// Moteurs
	{ words: ['relax', 'détends-toi', 'repos', 'déstiffène', 'soft', 'mou'], relax: true },
	{ words: ['stiffen', 'raidis-toi', 'active-toi', 'réveille-toi', 'dur'], stiffen: true },
];

var mediaRecorder = null;
var audioChunks = [];
var isRecording = false;
var currentMode = 'speak';
var currentSpeed = parseFloat(localStorage.getItem('woz_vocal_speed') || '0.5');
var currentPitch = parseInt(localStorage.getItem('woz_vocal_pitch') || '100', 10);
var currentRate = parseInt(localStorage.getItem('woz_vocal_rate') || '100', 10);
var currentVolume = parseInt(localStorage.getItem('woz_vocal_volume') || '80', 10);
var PRESETS_KEY = 'woz_vocal_presets';
var savedTexts = {};
var serverPresets = {};
var behaviors = {};
var gestureCat = '';
var gestureSubCat = '';
var voiceList = [];
var VOICE_PALETTE = ['#e3f2fd', '#fff9c4', '#ffe0b2', '#ffcdd2', '#e1bee7', '#d7ccc8', '#b2dfdb', '#c8e6c9', '#f8bbd0', '#ffe082'];

function voiceColor(nom) {
	var h = 0;
	for (var i = 0; i < nom.length; i++) {
		h = (h + nom.charCodeAt(i)) % VOICE_PALETTE.length;
	}
	return VOICE_PALETTE[h];
}

try { serverPresets = JSON.parse(localStorage.getItem(PRESETS_KEY)) || {}; } catch (e) { }

function speakPayload(text) {
	return { speak_text: text, pitch: currentPitch, rate: currentRate, volume: currentVolume };
}

function readSliders() {
	return {
		pitch: parseInt(document.getElementById('pitch-slider').value, 10),
		rate: parseInt(document.getElementById('rate-slider').value, 10),
		volume: parseInt(document.getElementById('volume-slider').value, 10)
	};
}

function setVoice(v) {
	currentPitch = v.pitch; currentRate = v.rate; currentVolume = v.volume;
	['pitch', 'rate', 'volume'].forEach(function (k) {
		document.getElementById(k + '-slider').value = v[k];
		document.getElementById(k + '-value').textContent = v[k];
		localStorage.setItem('woz_vocal_' + k, String(v[k]));
	});
}

function loadPreset() {
	return serverPresets;
}

function tagName(name) {
	return name.toLowerCase().trim().replace(/\s+/g, '_').replace(/[^\p{L}\p{N}_]/gu, '');
}

function appliquerPreset() {
	var name = document.getElementById('preset-select').value;
	if (!name) { setStatus('error', 'Choisissez un preset dans la liste.'); return; }
	var box = document.getElementById('speak-text');
	var start = box.selectionStart;
	var tag = '<' + name + '>';
	box.setRangeText(tag, start, start, 'end');
	box.focus();
	box.setSelectionRange(start + tag.length, start + tag.length);
	renderHighlight();
}

function refreshPresetList(selected) {
	var sel = document.getElementById('preset-select');
	sel.innerHTML = '<option value=""> -Preset- </option>';
	var presets = loadPreset()
	Object.keys(presets).sort().forEach(function (name) {
		var o = document.createElement('option');
		o.value = name;
		o.textContent = name;
		sel.appendChild(o);
	})
	sel.value = selected || '';
	renderVoicePalette();
}

function setMode(mode) {
	currentMode = mode;
	['repeat', 'command', 'speak'].forEach(function (m) {
		document.getElementById('mode-' + m).classList.toggle('vocal-mode-btn--on', m === mode);
	});
	var speak = mode === 'speak';
	document.getElementById('speak-panel').style.display = speak ? 'flex' : 'none';
	document.getElementById('btn-mic').style.display = speak ? 'none' : '';
	document.getElementById('interim-text').style.display = speak ? 'none' : '';
	document.getElementById('body-left').style.display = speak ? '' : 'none';
	document.getElementById('body-right').style.display = speak ? '' : 'none';
	var desc = document.getElementById('mode-desc-repeat');
	if (desc) desc.style.display = mode === 'repeat' ? '' : 'none';
}

function startRecording() {
	navigator.mediaDevices.getUserMedia({ audio: true })
		.then(function (stream) {
			audioChunks = [];
			mediaRecorder = new MediaRecorder(stream);

			mediaRecorder.ondataavailable = function (e) {
				if (e.data.size > 0) audioChunks.push(e.data);
			};

			mediaRecorder.onstop = function () {
				stream.getTracks().forEach(function (t) { t.stop(); });
				var blob = new Blob(audioChunks, { type: mediaRecorder.mimeType });
				console.log("MediaRecorder MIME:", mediaRecorder.mimeType);
				console.log("Audio chunks:", audioChunks.length);
				console.log("Blob size:", blob.size);
				console.log("Blob type:", blob.type);

				sendForTranscription(blob);
			};

			mediaRecorder.start();
			isRecording = true;
			setStatus('listening', 'En écoute... (cliquez pour arrêter)');
			document.getElementById('btn-mic').classList.add('vocal-btn--active');
			document.querySelector('.vocal-mic-label').textContent = 'Cliquer pour arrêter';
		})
		.catch(function (err) {
			if (err.name === 'NotAllowedError' || err.name === 'PermissionDeniedError') {
				setStatus('error', 'Micro refusé — autorisez l\'accès au micro dans le navigateur.');
			} else if (err.name === 'NotFoundError') {
				setStatus('error', 'Aucun microphone détecté.');
			} else {
				setStatus('error', 'Erreur micro: ' + err.message);
			}
		});
}

function stopRecording() {
	if (mediaRecorder && mediaRecorder.state !== 'inactive') {
		mediaRecorder.stop();
		isRecording = false;
		document.getElementById('btn-mic').classList.remove('vocal-btn--active');
		document.querySelector('.vocal-mic-label').textContent = 'Appuyer pour parler';
		setStatus('idle', 'Transcription en cours...');
	}
}

function sendForTranscription(blob) {
	console.log("Sending audio:", blob.size, "bytes");
	var formData = new FormData();
	formData.append('audio', blob, 'audio.webm');
	$.ajax({
		url: WOZ_BASE + '/woz_transcribe',
		type: 'POST',
		data: formData,
		processData: false,
		contentType: false,
		success: function (data) {
			if (data.text && data.text.trim()) {
				dispatch(data.text.trim());
			} else {
				setStatus('idle', 'Rien entendu — réessayez.');
			}
		},

		error: function (xhr) {
			var msg = (xhr.responseJSON && xhr.responseJSON.error) ? xhr.responseJSON.error : 'Erreur serveur';
			setStatus('error', msg);
		}
	});
}

function normalize(s) {
	return s.toLowerCase()
		.normalize('NFD').replace(/[̀-ͯ]/g, '')
		.replace(/[^a-z0-9\s]/g, ' ')
		.replace(/\s+/g, ' ')
		.trim();
}

function dispatch(text) {
	addToHistory(text);
	if (currentMode === 'repeat') {
		var payload = speakPayload(text);
		payload.parse = true;
		payload.presets = loadPreset();
		sendPost(payload);
		setStatus('idle', '« ' + text + ' »');
		return;
	}
	var norm = normalize(text);
	var matched = false;
	for (var i = 0; i < VOICE_COMMANDS.length; i++) {
		var cmd = VOICE_COMMANDS[i];
		for (var j = 0; j < cmd.words.length; j++) {
			if (norm.indexOf(normalize(cmd.words[j])) !== -1) {
				if (cmd.motion) sendPost({ motion: cmd.motion, speed: currentSpeed });
				if (cmd.relax) sendPost({ relax: true });
				if (cmd.stiffen) sendPost({ stiffen: true });
				setStatus('idle', '✓ « ' + text + ' » → ' + cmd.words[j]);
				matched = true;
				break;
			}
		}
		if (matched) break;
	}
	if (!matched) {
		var payload = speakPayload(text);
		payload.parse = true;
		payload.presets = loadPreset();
		sendPost(payload);
		setStatus('idle', '? « ' + text + ' » → répété');
	}
}

function sendPost(payload) {
	$.ajax({
		url: WOZ_BASE + '/woz', type: 'POST', contentType: 'application/json',
		data: JSON.stringify(payload),
		error: function (xhr) {
			var msg = (xhr.responseJSON && xhr.responseJSON.error) || 'Erreur serveur';
			setStatus('error', msg);
		}
	});
}

function addToHistory(text) {
	var box = document.getElementById('history');
	var entry = document.createElement('div');
	entry.className = 'vocal-history-entry';
	entry.innerHTML = '<span class="vocal-time"></span><span class="vocal-mode-icon"></span><span class="vocal-text"></span>';
	entry.children[0].textContent = new Date().toLocaleTimeString('fr-FR', { hour: '2-digit', minute: '2-digit', second: '2-digit' });
	entry.children[1].textContent = { repeat: '🔊', command: '🤖', speak: '💬' }[currentMode];
	entry.children[2].textContent = text.length > 80 ? text.slice(0, 80) + '…' : text;
	box.insertBefore(entry, box.firstChild);
	while (box.children.length > 20) box.removeChild(box.lastChild);
}

function setStatus(type, msg) {
	var el = document.getElementById('vocal-status');
	el.className = 'vocal-status vocal-status--' + type;
	el.textContent = msg;
}

function behaviorTree() {
	var tree = {};
	Object.keys(behaviors).forEach(function (name) {
		var parts = behaviors[name].split('/');
		var cat = parts[2];
		var subcat = parts.length > 4 ? parts[3] : '';
		if (!tree[cat]) tree[cat] = {};
		tree[cat][subcat] = true;
	});
	return tree;
}

function renderGestureCats() {
	var tree = behaviorTree();
	var catSel = document.getElementById('gesture-cat');
	catSel.innerHTML = '<option value="">-Catégorie : toutes-</option>';
	Object.keys(tree).sort().forEach(function (cat) {
		var o = document.createElement('option');
		o.value = cat;
		o.textContent = cat;
		catSel.appendChild(o);
	});
	renderGestureSubs();
}

function renderGestureSubs() {
	var tree = behaviorTree();
	var subSel = document.getElementById('gesture-sub');
	var subs = tree[gestureCat] || {};
	var names = Object.keys(subs).filter(function (s) { return s; }).sort();
	subSel.innerHTML = '<option value="">-Sous catégorie : toutes-</option>';
	names.forEach(function (sub) {
		var o = document.createElement('option');
		o.value = sub;
		o.textContent = sub;
		subSel.appendChild(o);
	});
	subSel.style.display = names.length ? '' : 'none';
	gestureSub = '';
}

function renderBehaviors(filter) {
	var sel = document.getElementById('behavior-select');
	var cur = sel.value;
	sel.innerHTML = '';
	filter = (filter || '').toLowerCase();
	Object.keys(behaviors).sort().forEach(function (name) {
		var parts = behaviors[name].split('/');
		if (gestureCat && (parts[2] || 'Autres') !== gestureCat) {
			return;
		}
		if (gestureCat && (parts.length > 4 ? parts[3] : '') !== gestureSub) {
			return;
		}
		if (filter && name.toLowerCase().indexOf(filter) === -1 &&
			behaviors[name].toLowerCase().indexOf(filter) === -1) {
			return;
		}

		var o = document.createElement('option');
		o.value = name;
		o.textContent = name;
		sel.appendChild(o);
	});
	if (current) sel.value = current;
}

function fetchBehaviors() {
	$.getJSON(WOZ_BASE + '/woz_behaviors', function (data) {
		behaviors = (data && data.behaviors) || {};
		renderGestureCats();
		renderBehaviors('');
	}).fail(function (xhr) {
		setStatus('error', 'Erreur ' + xhr.status + ' : chargement des gestes impossible');
	});
}

function escapeHtml(s) {
	return s.replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;');
}

function insertAtCursor(text) {
	var box = document.getElementById('speak-text');
	var start = box.selectionStart || 0;
	var end = box.selectionEnd || 0;
	box.value = box.value.slice(0, start) + text + box.value.slice(end);
	box.focus();
	var pos = start + text.length;
	box.setSelectionRange(pos, pos);
	renderHighlight();
}

function dropCaret(box, x, y) {
	if (document.caretRangeFromPoint) {
		var r = document.caretRangeFromPoint(x, y);
		if (r && r.startContainer === box) {
			return r.startOffset;
		}
	}
	if (document.caretPositionFromPoint) {
		var p = document.caretPositionFromPoint(x, y);
		if (p && p.offsetNode === box) {
			return p.offset;
		}
	}
	return null;
}

function makeVoiceChip(name) {
	var chip = document.createElement('span');
	chip.className = 'vocal-voice-chip';
	chip.textContent = '<' + name + '>';
	chip.style.background = voiceColor(name.toLowerCase());
	chip.draggable = true;
	chip.title = 'Glisser dans le texte, ou cliquer pour insérer au curseur';
	chip.addEventListener('dragstart', function (e) {
		e.dataTransfer.setData('text/plain', '<' + name + '>');
		e.dataTransfer.effectAllowed = 'copy';
	});
	chip.addEventListener('click', function () {
		insertAtCursor('<' + name + '>');
	});
	return chip;
}

function renderVoicePalette() {
	var pal = document.getElementById('voice-palette');
	pal.innerHTML = '';
	voiceList.concat(Object.keys(serverPresets)).sort().forEach(function (name) {
		pal.appendChild(makeVoiceChip(name));
	});
}

function fetchVoices() {
	$.getJSON(WOZ_BASE + '/woz_voices', function (data) {
		voiceList = (data && data.voices) || [];
		renderVoicePalette();
	}).fail(function (xhr) {
		setStatus('error', 'Erreur ' + xhr.status + ' : chargement des voix impossible');
	});
}

function renderHighlight() {
	var box = document.getElementById('speak-text');
	var pre = document.getElementById('speak-highlight');
	var html = escapeHtml(box.value);
	html = html.replace(/&lt;(\w+)&gt;/g, '<span class="hl-tag">&lt;$1&gt;</span>')
	html = html.replace(/\^start\([^)]*\)|\^stop(?:\([^)]*\))?/g, '<span class="hl-ges">$&</span >');
	pre.innerHTML = html + '\n';
	pre.scrollTop = box.scrollTop;
	pre.scrollLeft = box.scrollLeft;
}

function insertGeste(name) {
	var box = document.getElementById('speak-text');
	var start = box.selectionStart || 0;
	var end = box.selectionEnd || 0;
	var before = box.value.slice(0, start);
	var sel = box.value.slice(start, end);
	var after = box.value.slice(end);
	if (sel) {
		box.value = before + '^start(' + name + ') ' + sel + ' ^stop' + after;
		box.focus();
		var pos = (before + '^start(' + name + ') ' + sel + ' ^stop').length;
		box.setSelectionRange(pos, pos);
	} else {
		box.value = before + '^start(' + name + ') ^stop ' + after;
		box.focus();
		var pos2 = (before + '^start(' + name + ') ').length;
		box.setSelectionRange(pos2, pos2);
	}
	renderHighlight();
}

function onLoad() {
	setMode('speak');
	fetchBehaviors();
	fetchVoices();
	if (!navigator.mediaDevices || !window.MediaRecorder) {
		setStatus('error', 'Navigateur non supporté pour l\'audio.');
		document.getElementById('btn-mic').disabled = true;
		return;
	}
	setStatus('idle', 'Prêt');

	document.getElementById('btn-mic').addEventListener('click', function () {
		if (isRecording) {
			stopRecording();
		} else {
			startRecording();
		}
	});

	['repeat', 'command', 'speak'].forEach(function (m) {
		document.getElementById('mode-' + m).addEventListener('click', function () { setMode(m); });
	});
	document.getElementById('btn-apply-preset').addEventListener('click', appliquerPreset);

	document.getElementById('gesture-search').addEventListener('input', function () {
		renderBehaviors(this.value);
	});
	document.getElementById('gesture-cat').addEventListener('change', function () {
		gestureCat = this.value;
		renderGestureSubs();
		renderBehaviors(document.getElementById('gesture-search').value);
	});
	document.getElementById('gesture-sub').addEventListener('change', function () {
		gestureSub = this.value;
		renderBehaviors(document.getElementById('gesture-search').value);
	});
	document.getElementById('btn-gesture-add').addEventListener('click', function () {
		var name = document.getElementById('behavior-select').value;
		if (!name) {
			setStatus('error', 'Choisis un geste dans la liste');
			return;
		}
		insertGeste(name);
		setStatus('idle', 'Geste inséré : ' + name);
	});

	setVoice({ pitch: currentPitch, rate: currentRate, volume: currentVolume });
	['pitch', 'rate', 'volume'].forEach(function (k) {
		document.getElementById(k + '-slider').addEventListener('input', function () {
			setVoice(readSliders());
		});
	});

	// Presets
	refreshPresetList();
	document.getElementById('preset-select').addEventListener('change', function () {
		var name = this.value, p = loadPreset()[name];
		if (!p) return;
		setVoice(p);
		document.getElementById('preset-name').value = name;
	});

	function fetchSaved(cb) {
		$.getJSON(WOZ_BASE + '/woz_texts', function (data) {
			data = data || {};
			savedTexts = data.texts || {};
			serverPresets = data.presets || {};
			localStorage.setItem(PRESETS_KEY, JSON.stringify(serverPresets));
			refreshTextList();
			refreshPresetList();
			if (cb) cb();
		}).fail(function (xhr) {
			var msg = (xhr.responseJSON && xhr.responseJSON.error) ||
				('Erreur ' + xhr.status + ' : chargement des textes impossible');
			setStatus('error', msg);
		});
	}
	function refreshTextList(selected) {
		var sel = document.getElementById('text-select');
		sel.innerHTML = '<option value=""> -Texte- </option>';
		Object.keys(savedTexts).sort().forEach(function (name) {
			var o = document.createElement('option');
			o.value = name;
			o.textContent = name;
			sel.appendChild(o);
		});
		sel.value = selected || '';
	}

	document.getElementById('btn-text-save').addEventListener('click', function () {
		var name = document.getElementById('text-name').value.trim();
		var text = document.getElementById('speak-text').value;

		if (!name) { setStatus('error', 'Donnez un nom au texte.'); return; }
		if (!text.trim()) { setStatus('error', 'Le texte est vide.'); return; }
		$.ajax({
			url: WOZ_BASE + '/woz_texts', type: 'POST', contentType: 'application/json',
			data: JSON.stringify({ name: name, text: text }),
			success: function () {
				savedTexts[name] = text;
				refreshTextList(name);
				setStatus('idle', 'Texte " ' + name + ' " enregistré');
			},
			error: function (xhr) {
				var msg = (xhr.responseJSON && xhr.responseJSON.error) || 'Erreur serveur';
				setStatus('error', msg);
			}
		})
	});

	document.getElementById('btn-text-load').addEventListener('click', function () {
		var name = document.getElementById('text-select').value;
		if (!name) { setStatus('error', 'Choisissez un texte dans la liste'); return; }
		var apply = function () {
			document.getElementById('speak-text').value = savedTexts[name] || '';
			document.getElementById('text-name').value = name;
			renderHighlight();
			setStatus('idle', 'Texte " ' + name + ' " chargé');
		};
		if (savedTexts[name] !== undefined) { apply(); return; }
		fetchSaved(apply);
	});
	fetchSaved();

	document.getElementById('btn-preset-save').addEventListener('click', function () {
		var name = tagName(document.getElementById('preset-name').value);
		if (!name) { setStatus('error', 'Donnez un nom au preset.'); return; }
		serverPresets[name] = readSliders();
		refreshPresetList(name);
		$.ajax({
			url: WOZ_BASE + '/woz_texts', type: 'POST', contentType: 'application/json',
			data: JSON.stringify({ presets: serverPresets }),
			success: function () {
				localStorage.setItem(PRESETS_KEY, JSON.stringify(serverPresets));
				setStatus('idle', 'Preset "' + name + ' " enregistré');
			},
			error: function (xhr) {
				var msg = (xhr.responseJSON && xhr.responseJSON.error) || 'Erreur serveur';
				setStatus('error', msg);
				delete serverPresets[name];
				refreshPresetList();
			}
		});
	});
	document.getElementById('btn-preset-delete').addEventListener('click', function () {
		var name = document.getElementById('preset-select').value;
		if (!name || !confirm('Supprimer le preset « ' + name + ' » ?')) return;
		delete serverPresets[name];
		localStorage.setItem(PRESETS_KEY, JSON.stringify(serverPresets));
		refreshPresetList();
		document.getElementById('preset-name').value = '';
		$.ajax({
			url: WOZ_BASE + '/woz_texts', type: 'POST', contentType: 'application/json',
			data: JSON.stringify({ presets: serverPresets })
		});
	});

	// Ouverture d'un .txt
	document.getElementById('txt-file').addEventListener('change', function (e) {
		var f = e.target.files[0];
		if (!f) return;
		var r = new FileReader();
		r.onload = function () { document.getElementById('speak-text').value = r.result; renderHighlight(); };
		r.readAsText(f, 'utf-8');
		e.target.value = '';
	});


	function envoyerTexte() {
		var box = document.getElementById('speak-text');
		var text = box.value.trim();
		if (!text) return;
		addToHistory(text);
		var payload = speakPayload(text);
		payload.parse = true;
		payload.presets = loadPreset();
		sendPost(payload);
		setStatus('idle', '« ' + text + ' »');
	}
	document.getElementById('btn-speak').addEventListener('click', envoyerTexte);
	var box = document.getElementById('speak-text');
	box.addEventListener('keydown', function (e) {
		if (e.key === 'Enter' && (e.ctrlKey || e.metaKey)) { e.preventDefault(); envoyerTexte(); }
	});
	box.addEventListener('input', renderHighlight);
	box.addEventListener('dragover', function (e) {
		e.preventDefault();
		e.dataTransfer.dropEffect = 'copy';
	});
	box.addEventListener('drop', function (e) {
		e.preventDefault();
		var tag = e.dataTransfer.getData('text/plain');
		if (!tag) return;
		var pos = dropCaret(box, e.clientX, e.clientY);
		if (pos === null) pos = box.selectionStart || 0;
		box.value = box.value.slice(0, pos) + tag + box.value.slice(pos);
		box.focus();
		box.setSelectionRange(pos + tag.length, pos + tag.length);
		renderHighlight();
	});
	box.addEventListener('scroll', function () {
		var pre = document.getElementById('speak-highlight');
		pre.scrollTop = this.scrollTop;
		pre.scrollLeft = this.scrollLeft;
	});
	renderHighlight();
}
