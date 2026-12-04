"""Exercise neutral inputs, validation precedence and independent revisions."""
from copy import deepcopy
from types import SimpleNamespace as NS

import pytest

from cifereca.config import Config
from cifereca.plugin_api import AccountOptionField, ProviderDescriptor, ProviderCapabilities
from cifereca.gui.settings_draft import build_settings_draft, SettingsValidationError
from cifereca.gui.settings_model import SettingsRevisionState


@pytest.fixture
def editor(tmp_path):
    config = Config(tmp_path / 'config.json')
    config.set('identities', [{'id': 'alice', 'directory_name': 'alice'}])
    config.set('providers.accounts', [])
    values = {
        'identities': [dict(id='alice', label='Alice', directory='alice',
                                  adept_profile='', languages=' FR, en ', prefer_vo=True)],
        'accounts': [], 'provider_downloads': {},
        'levels': ['errors', 'normal', 'verbose', 'trace'], 'diagnostics_level_index': 1,
        'vault_profiles': ['Android', 'Desktop'], 'vault_profile_index': 0,
        'diagnostics_enabled': True, 'experimental_actions': False, 'backup_enabled': False,
        'allow_unlinked_acquisition': False, 'backup_interval': '60',
        'library_directory': str(tmp_path / 'books'), 'backup_directory': '',
        'download_command': '', 'post_download_command': '', 'download_directory': '',
        'ebook_directory': '', 'audiobook_directory': '', 'ai': {},
    }
    return config, values


def validate(editor, **kwargs):
    config, values = editor
    options = dict(descriptors={}, public_ids=set(), current_dirs={'alice': 'alice'})
    options.update(kwargs)
    return build_settings_draft(config, values, **options)


def account(provider, identity='alice', account_id='source'):
    return dict(id=account_id, provider=provider, label='', identity=identity,
                enabled=True, fields={'username': 'synthetic-user'}, original_options={})


def descriptor(provider, state='ready'):
    return NS(id=provider, state=state, display_name=provider,
              credential_fields=[NS(key='username')])

def source_selection_descriptor(provider, key='primary_paris_connection_id'):
    """Synthetic plugin declares the owner-selection key; CoreUI must not know its brand."""
    result = descriptor(provider)
    result.manual_borrow_policy = NS(source_selection_key=key)
    return result


def test_draft_neither_mutates_config_nor_writes_and_preserves_missing_adept_profile(editor):
    config, values = editor
    before = deepcopy(config.data)
    values['identities'].append(dict(id='bob', label='', directory='bob',
        adept_profile='missing-profile', languages='', prefer_vo=False))
    draft = validate(editor)
    assert config.data == before and not config.path.exists()
    assert draft.data['identities'][0]['preferences']['reading_languages'] == ['fr', 'en']
    assert draft.data['identities'][0]['adept_profile'] == ''
    assert draft.data['identities'][1]['adept_profile'] == 'missing-profile'
    assert draft.data['identities'][1]['label'] == 'bob'
    assert draft.data['identities'][1]['preferences']['reading_languages'] == ['fr']
    draft.data['identities'][0]['label'] = 'Changed'
    assert values['identities'][0]['label'] == 'Alice' and config.data == before


@pytest.mark.parametrize('change,message', [
    ('empty', 'au moins une identité'), ('bad_id', 'Identité invalide'),
    ('duplicate_id', 'Identité dupliquée'), ('duplicate_dir', 'Répertoire d’identité dupliqué'),
    ('outside_dir', 'sous-répertoire direct'), ('unknown_account', 'Identité inconnue'),
    ('bad_command', 'Commande de téléchargement invalide'),
    ('bad_provider_command', 'Commande de téléchargement invalide'),
])
def test_invalid_values_raise_without_changing_config(editor, change, message):
    config, values = editor
    before = deepcopy(config.data)
    descriptors = {'paris': descriptor('paris')}
    if change == 'empty': values['identities'] = []
    if change == 'bad_id': values['identities'][0]['id'] = 'bad/id'
    if change.startswith('duplicate'):
        row = deepcopy(values['identities'][0])
        row['id'] = 'alice' if change == 'duplicate_id' else 'bob'
        values['identities'].append(row)
    if change == 'outside_dir': values['identities'][0]['directory'] = '/outside/alice'
    if change == 'unknown_account': values['accounts'] = [account('paris', 'missing')]
    if change == 'bad_command': values['download_command'] = 'unclosed "'
    if change == 'bad_provider_command':
        values['provider_downloads'] = {'paris': dict(command='unclosed "', post='')}
    with pytest.raises(SettingsValidationError, match=message):
        validate(editor, descriptors=descriptors)
    assert config.data == before and not config.path.exists()


def test_unavailable_public_and_unknown_accounts_are_preserved(editor):
    config, values = editor
    rows = [dict(id=p, provider=p, identity_id='alice', options={'kept': True})
            for p in ('unknown', 'broken', 'public', 'paris')]
    config.set('providers.accounts', rows)
    descriptors = {p: descriptor(p, 'error' if p == 'broken' else 'ready')
                   for p in ('broken', 'public', 'paris')}
    replacement = account('paris')
    replacement['original_options'] = {'kept': 'option'}
    replacement['option_fields'] = {'base_url': ' '}
    descriptors['paris'].account_options = (
        AccountOptionField('base_url', 'URL du portail', default='https://bibliotheques.paris.fr'),
    )
    values['accounts'] = [replacement]
    draft = validate(editor, descriptors=descriptors, public_ids={'public'})
    accounts = draft.data['providers']['accounts']
    assert accounts[:3] == config.provider_accounts()[:3]
    assert len(accounts) == 4
    assert accounts[3]['credentials'] == {'username': 'synthetic-user'}
    assert accounts[3]['options'] == {'kept': 'option', 'base_url': 'https://bibliotheques.paris.fr'}
    assert accounts[3]['identity_id'] == 'alice'


def test_two_kobo_accounts_cannot_share_one_identity(editor):
    values = editor[1]
    values['accounts'] = [account('kobo', account_id='one'), account('kobo', account_id='two')]
    kobo = descriptor('kobo')
    kobo.max_accounts_per_identity = 1
    with pytest.raises(SettingsValidationError, match='au plus 1 compte'):
        validate(editor, descriptors={'kobo': kobo})
    values['identities'].append(dict(id='bob', label='Bob', directory='bob',
        adept_profile='', languages='fr', prefer_vo=False))
    values['accounts'][1]['identity'] = 'bob'
    assert len(validate(editor, descriptors={'kobo': kobo}).data['providers']['accounts']) == 2


def test_commands_remain_argument_lists_and_legacy_kobo_config_is_opaque(editor):
    values = editor[1]
    values['download_command'] = 'downloader "{file}" --title "two words"'
    values['backup_interval'] = '1'
    values['vault_profile_index'] = 50
    values['provider_downloads'] = {'paris': dict(directory='p', ebook='e',
        audiobook='a', command='tool "two words"', post='')}
    draft = validate(editor)
    assert draft.data['downloads']['command'] == ['downloader', '{file}', '--title', 'two words']
    assert draft.data.get('kobo_backup') == editor[0].data.get('kobo_backup')
    assert draft.data['providers']['settings']['paris']['downloads']['command'] == ['tool', 'two words']


def test_unrelated_settings_save_preserves_provider_download_extensions(editor):
    """#3731: CoreUI must not discard future provider-owned download options."""
    config, values = editor
    config.set('downloads', {
        'directory': 'old-global',
        'content_type_directories': {
            'ebook': 'old-books', 'audiobook': 'old-audio',
            'comic': 'preserve-global-comics',
        },
        'command': ['legacy-global'],
        'provider_contract_extension': {'mode': 'keep', 'enabled': False},
    })
    config.set('providers.settings.future-provider', {
        'other_provider_key': {'opaque': 12},
        'downloads': {
            'directory': 'old-provider',
            'content_type_directories': {
                'ebook': 'old-epub', 'comic': 'preserve-provider-comics',
            },
            'command': ['old-tool'],
            'custom_delivery_policy': {'future_version': 2, 'enabled': False},
        },
    })
    # A provider not exposed in Settings must keep ALL its configuration.
    config.set('providers.settings.offline-provider', {
        'downloads': {'custom_delivery_policy': {'preserved': True}},
    })
    before = deepcopy(config.data)
    values['identities'][0]['label'] = 'New label'
    values['download_directory'] = 'new-global'
    values['ebook_directory'] = 'new-books'
    values['provider_downloads']['future-provider'] = {
        'directory': 'new-provider', 'ebook': 'new-epub', 'audiobook': '',
        'command': 'tool --safe', 'post': '',
    }
    draft = validate(editor)
    global_downloads = draft.data['downloads']
    assert global_downloads['directory'] == 'new-global'
    assert global_downloads['content_type_directories'] == {
        'ebook': 'new-books', 'audiobook': '', 'comic': 'preserve-global-comics',
    }
    assert global_downloads['provider_contract_extension'] == {
        'mode': 'keep', 'enabled': False,
    }
    provider_settings = draft.data['providers']['settings']['future-provider']
    assert provider_settings['other_provider_key'] == {'opaque': 12}
    downloads = provider_settings['downloads']
    assert downloads['directory'] == 'new-provider'
    assert downloads['content_type_directories'] == {
        'ebook': 'new-epub', 'audiobook': '', 'comic': 'preserve-provider-comics',
    }
    assert downloads['command'] == ['tool', '--safe']
    assert downloads['custom_delivery_policy'] == {
        'future_version': 2, 'enabled': False,
    }
    assert draft.data['providers']['settings']['offline-provider'] == (
        before['providers']['settings']['offline-provider']
    )
    assert config.data == before


@pytest.mark.parametrize('legacy', [None, False, [], 'broken'])
def test_untyped_historical_download_settings_are_safely_rebuilt(editor, legacy):
    config, values = editor
    config.set('downloads', legacy)
    config.set('providers.settings.synthetic', {'downloads': legacy})
    values['provider_downloads'] = {
        'synthetic': dict(directory='safe', ebook='', audiobook='',
                          command='', post=''),
    }
    before = deepcopy(config.data)
    draft = validate(editor)
    assert draft.data['downloads']['command'] == []
    assert draft.data['providers']['settings']['synthetic']['downloads']['directory'] == 'safe'
    assert config.data == before


def test_active_tasks_only_block_actual_directory_changes(editor):
    assert not validate(editor, has_active_tasks=True).directory_change
    editor[1]['identities'][0]['directory'] = 'renamed'
    with pytest.raises(SettingsValidationError, match='Attendez la fin'):
        validate(editor, has_active_tasks=True)
    assert validate(editor).directory_change


def test_only_dirty_ai_is_normalized_and_errors_keep_safe_title(editor):
    config, values = editor
    before = deepcopy(config.data)
    values['ai'] = {'endpoint': 'https://user:synthetic-secret@example.test/private?token=synthetic'}
    assert validate(editor).data['llm'] == config.get('llm')
    with pytest.raises(SettingsValidationError) as caught:
        validate(editor, ai_dirty=True)
    assert caught.value.title == 'Configuration IA invalide'
    assert 'synthetic-secret' not in str(caught.value) and '/private' not in str(caught.value)
    assert config.data == before
    values['ai'] = dict(enabled=True, endpoint='http://127.0.0.1:11434/v1/chat/completions',
                        model='synthetic', api_key_env='SYNTHETIC_KEY_NAME')
    draft = validate(editor, ai_dirty=True)
    assert draft.ai_restart_required and draft.data['llm']['api_key_env'] == 'SYNTHETIC_KEY_NAME'


def test_error_precedence_is_identity_then_command_then_ai_without_legacy_kobo(editor):
    values = editor[1]
    values['identities'][0]['id'] = '/'
    values['download_command'] = '"'
    values['ai'] = {'enabled': True}
    values['backup_interval'] = 'invalid'
    with pytest.raises(SettingsValidationError, match='Identité invalide'): validate(editor, ai_dirty=True)
    values['identities'][0]['id'] = 'alice'
    with pytest.raises(SettingsValidationError, match='Commande de téléchargement'): validate(editor, ai_dirty=True)
    values['download_command'] = ''
    with pytest.raises(SettingsValidationError, match='Indiquer l’adresse'): validate(editor, ai_dirty=True)
    assert validate(editor).data.get('kobo_backup') == editor[0].data.get('kobo_backup')


def test_revision_snapshot_is_independent_and_later_edits_remain_dirty():
    state = SettingsRevisionState(['accounts', 'ai', 'diagnostic'])
    assert state.mark_dirty('accounts')
    assert not state.mark_dirty('diagnostic') and not state.dirty('diagnostic')
    saved = state.snapshot()
    state.mark_dirty('accounts'); state.mark_dirty('ai')
    state.commit(saved)
    assert state.dirty('accounts') and state.dirty('ai')
    state.reset('ai')
    assert not state.dirty('ai') and state.dirty('accounts')
    current = state.snapshot(); current['accounts'] = 999
    assert state.snapshot()['accounts'] == 2
    state.commit(state.snapshot())
    assert not state.dirty('accounts')


def test_unknown_provider_descriptor_options_are_defaults_not_core_provider_rules(editor):
    config, values = editor
    values['accounts'] = [account('synthetic-provider')]
    values['accounts'][0]['original_options'] = {'untouched': 'kept', 'endpoint': 'old'}
    values['accounts'][0]['option_fields'] = {'endpoint': '   '}
    spec = AccountOptionField('endpoint', 'Endpoint', default='https://source.example/api')
    provider = ProviderDescriptor(
        id='synthetic-provider', display_name='Synthetic', description='', state='ready',
        capabilities=ProviderCapabilities(), account_options=(spec,),
        max_accounts_per_identity=1,
    )
    draft = validate(editor, descriptors={'synthetic-provider': provider})
    assert draft.data['providers']['accounts'][0]['options'] == {
        'untouched': 'kept', 'endpoint': 'https://source.example/api',
    }
    assert config.provider_accounts() == []  # draft is non-mutating


def test_descriptor_limit_is_enforced_for_arbitrary_providers(editor):
    values = editor[1]
    values['accounts'] = [account('synthetic', account_id='first'),
                          account('synthetic', account_id='second')]
    spec = descriptor('synthetic')
    spec.max_accounts_per_identity = 1
    with pytest.raises(SettingsValidationError, match='au plus 1 compte'):
        validate(editor, descriptors={'synthetic': spec})
    values['identities'].append(dict(id='bob', label='Bob', directory='bob',
        adept_profile='', languages='fr', prefer_vo=False))
    values['accounts'][1]['identity'] = 'bob'
    assert len(validate(editor, descriptors={'synthetic': spec}).data['providers']['accounts']) == 2


def test_descriptor_required_option_refuses_blank_without_dropping_existing_config(editor):
    config, values = editor
    values['accounts'] = [account('synthetic')]
    values['accounts'][0]['option_fields'] = {'endpoint': '  '}
    spec = descriptor('synthetic')
    spec.account_options = (AccountOptionField('endpoint', 'Endpoint', required=True),)
    before = deepcopy(config.data)
    with pytest.raises(SettingsValidationError, match='Option obligatoire : Endpoint'):
        validate(editor, descriptors={'synthetic': spec})
    assert config.data == before
    values['accounts'][0]['option_fields']['endpoint'] = ' https://source.example '
    result = validate(editor, descriptors={'synthetic': spec})
    assert result.data['providers']['accounts'][0]['options']['endpoint'] == 'https://source.example'


def test_retired_global_unlinked_bypass_is_preserved_not_rewritten(editor):
    """#3196: save a current settings draft without consuming legacy override."""
    config, values = editor
    config.set("kobo_backup.allow_unlinked_acquisition", True)
    values.pop("allow_unlinked_acquisition")
    original = deepcopy(config.data)
    draft = validate(editor)
    assert draft.data["kobo_backup"]["allow_unlinked_acquisition"] is True
    assert config.data == original
    config.set("kobo_backup.allow_unlinked_acquisition", False)
    assert validate(editor).data["kobo_backup"]["allow_unlinked_acquisition"] is False


@pytest.mark.parametrize(
    ("persisted", "spoofed"),
    [(False, True), (True, False), ("true", True), (1, False), (None, True)],
)
def test_generic_settings_save_preserves_readonly_legacy_kobo_enable_flag(
    editor, persisted, spoofed,
):
    config, values = editor
    config.set("kobo_backup.enabled", persisted)
    config.set("kobo_backup.allow_unlinked_acquisition", persisted)
    before = deepcopy(config.data)
    values["backup_enabled"] = spoofed
    # Another Settings section may be edited and saved simultaneously.
    values["identities"][0]["label"] = "Updated without global Kobo opt-in"
    draft = validate(editor)
    assert draft.data["kobo_backup"]["enabled"] == persisted
    assert draft.data["kobo_backup"]["allow_unlinked_acquisition"] == persisted
    assert draft.data["identities"][0]["label"] == "Updated without global Kobo opt-in"
    assert config.data == before
    assert not config.path.exists()


def test_kobo_legacy_enabled_absent_stays_absent_after_unrelated_settings_save(editor):
    config, values = editor
    config.data.setdefault("kobo_backup", {}).pop("enabled", None)
    original = deepcopy(config.data)
    values["backup_enabled"] = True
    values["backup_interval"] = "90"
    values["backup_directory"] = "KoboBooks"
    draft = validate(editor)
    assert "enabled" not in draft.data["kobo_backup"]
    assert draft.data["kobo_backup"] == original["kobo_backup"]
    assert config.data == original


@pytest.mark.parametrize("persisted", ["epub", "kepub", "pdf", "", None, 42])
def test_settings_save_preserves_legacy_kobo_format_without_ui_control(
    editor, persisted,
):
    config, values = editor
    config.set("kobo_backup.format", persisted)
    before = deepcopy(config.data)
    values["backup_interval"] = "90"
    values["identities"][0]["label"] = "Updated without changing Kobo format"
    draft = validate(editor)
    assert draft.data["kobo_backup"]["format"] == persisted
    assert draft.data.get("kobo_backup") == before.get("kobo_backup")
    assert draft.data["identities"][0]["label"] == (
        "Updated without changing Kobo format"
    )
    assert config.data == before
    assert not config.path.exists()


def test_settings_save_does_not_create_missing_obsolete_kobo_format(editor):
    config, values = editor
    config.data.setdefault("kobo_backup", {}).pop("format", None)
    before = deepcopy(config.data)
    values["backup_interval"] = "90"
    draft = validate(editor)
    assert "format" not in draft.data["kobo_backup"]
    assert draft.data.get("kobo_backup") == before.get("kobo_backup")
    assert config.data == before


@pytest.mark.parametrize("untyped", [
    None, False, 42, ["PRIVATE-VALUE"], {"endpoint": "PRIVATE-VALUE"},
])
def test_generic_provider_option_rejects_untyped_editor_snapshot_without_mutation(
    editor, untyped,
):
    config, values = editor
    values["accounts"] = [account("synthetic")]
    values["accounts"][0]["option_fields"] = {"endpoint": untyped}
    provider = descriptor("synthetic")
    provider.account_options = (
        AccountOptionField("endpoint", "Endpoint", required=True),
    )
    before = deepcopy(config.data)
    with pytest.raises(SettingsValidationError, match="Valeur d’option invalide : Endpoint"):
        validate(editor, descriptors={"synthetic": provider})
    assert config.data == before
    assert not config.path.exists()


def test_generic_provider_required_option_none_default_is_not_the_string_none(editor):
    config, values = editor
    values["accounts"] = [account("synthetic")]
    values["accounts"][0]["option_fields"] = {"endpoint": "  "}
    provider = descriptor("synthetic")
    provider.account_options = (
        AccountOptionField("endpoint", "Endpoint", default=None, required=True),
    )
    before = deepcopy(config.data)
    with pytest.raises(SettingsValidationError, match="Option obligatoire : Endpoint"):
        validate(editor, descriptors={"synthetic": provider})
    assert config.data == before
    values["accounts"][0]["option_fields"]["endpoint"] = " https://source.example "
    result = validate(editor, descriptors={"synthetic": provider})
    assert result.data["providers"]["accounts"][0]["options"]["endpoint"] == (
        "https://source.example"
    )


@pytest.mark.parametrize("bad_default", [123, False, {"endpoint": "PRIVATE"}])
def test_generic_provider_descriptor_cannot_install_nonstr_option_default(
    editor, bad_default,
):
    config, values = editor
    values["accounts"] = [account("synthetic")]
    values["accounts"][0]["option_fields"] = {"endpoint": ""}
    provider = descriptor("synthetic")
    provider.account_options = (
        AccountOptionField("endpoint", "Endpoint", default=bad_default),
    )
    before = deepcopy(config.data)
    with pytest.raises(SettingsValidationError, match="Défaut d’option invalide : Endpoint"):
        validate(editor, descriptors={"synthetic": provider})
    assert config.data == before


def test_generic_provider_optional_empty_uses_declared_text_default(editor):
    config, values = editor
    values["accounts"] = [account("synthetic")]
    values["accounts"][0]["option_fields"] = {"endpoint": "   "}
    provider = descriptor("synthetic")
    provider.account_options = (
        AccountOptionField(
            "endpoint", "Endpoint", default=" https://default.example/api ",
        ),
    )
    result = validate(editor, descriptors={"synthetic": provider})
    assert result.data["providers"]["accounts"][0]["options"]["endpoint"] == (
        "https://default.example/api"
    )
    assert config.provider_accounts() == []


def test_unknown_provider_account_is_preserved_verbatim_without_implicit_activation(editor):
    """#3731: absent descriptor must not delete or enable a stored account."""
    config, values = editor
    unknown = dict(
        id="fixture-1", provider="provider.future", identity_id="alice",
        enabled=False, credential_id="credential-opaque",
        credentials={"token": "unchanged-test-secret"},
        options={"future_switch": False, "nested": {"keep": 7}},
    )
    config.set("providers.accounts", [deepcopy(unknown)])
    saved = validate(editor)
    assert saved.data["providers"]["accounts"] == [unknown]
    assert config.provider_accounts() == [unknown]
    assert saved.data["providers"]["accounts"][0]["enabled"] is False


def test_provider_declared_account_limit_is_not_hardcoded_to_known_supplier(editor):
    """Unknown future providers get the same declarative cardinality contract."""
    values = editor[1]
    values["accounts"] = [
        account("provider.future", account_id="one"),
        account("provider.future", account_id="two"),
    ]
    plugin = descriptor("provider.future")
    plugin.max_accounts_per_identity = 1
    with pytest.raises(SettingsValidationError, match="au plus 1 compte"):
        validate(editor, descriptors={"provider.future": plugin})
    plugin.max_accounts_per_identity = 2
    saved = validate(editor, descriptors={"provider.future": plugin})
    assert len(saved.data["providers"]["accounts"]) == 2


@pytest.mark.parametrize("invalid", ["1", 1.0, True, None, {}, -0.5])
def test_legacy_backup_profile_index_is_not_consulted_by_generic_draft(editor, invalid):
    """#3731: obsolete input values have no authority to update provider state."""
    config, values = editor
    before = deepcopy(config.data)
    values["vault_profile_index"] = invalid
    draft = validate(editor)
    assert draft.data.get("kobo_backup") == before.get("kobo_backup")
    assert config.data == before


def test_legacy_backup_profile_index_out_of_range_is_ignored(editor):
    config, values = editor
    values["vault_profile_index"] = 99
    assert validate(editor).data.get("kobo_backup") == config.data.get("kobo_backup")


def test_generic_provider_duplicate_account_ids_rejected_before_save(editor):
    config, values = editor
    values['accounts'] = [
        account('future-provider', account_id='same'),
        account('future-provider', account_id='same'),
    ]
    before = deepcopy(config.data)
    with pytest.raises(SettingsValidationError, match='dupliqué'):
        validate(editor, descriptors={'future-provider': descriptor('future-provider')})
    assert config.data == before


def test_generic_provider_empty_account_id_rejected(editor):
    values = editor[1]
    values['accounts'] = [account('future-provider', account_id='')]
    with pytest.raises(SettingsValidationError, match='vide ou dupliqué'):
        validate(editor, descriptors={'future-provider': descriptor('future-provider')})


def test_provider_descriptor_disappearing_mid_edit_is_safe_error(editor):
    config, values = editor
    values['accounts'] = [account('future-provider', account_id='future-1')]
    before = deepcopy(config.data)
    with pytest.raises(SettingsValidationError, match='Fournisseur indisponible'):
        validate(editor, descriptors={})
    assert config.data == before


def test_preserved_unknown_provider_account_id_cannot_be_reused(editor):
    config, values = editor
    old = dict(id='existing', provider='retired-provider', identity_id='alice',
               label='Legacy', enabled=False, credentials={}, options={})
    config.set('providers.accounts', [old])
    values['accounts'] = [account('future-provider', account_id='existing')]
    with pytest.raises(SettingsValidationError, match='dupliqué'):
        validate(editor, descriptors={'future-provider': descriptor('future-provider')})
    assert config.provider_accounts() == [old]


@pytest.mark.parametrize("invalid", ["true", "false", 1, 0, None, [], {}])
def test_generic_provider_rejects_nonboolean_activation_without_mutation(editor, invalid):
    config, values = editor
    values['accounts'] = [account('future-provider')]
    values['accounts'][0]['enabled'] = invalid
    before = deepcopy(config.data)
    with pytest.raises(SettingsValidationError, match='Activation de compte invalide'):
        validate(editor, descriptors={'future-provider': descriptor('future-provider')})
    assert config.data == before


@pytest.mark.parametrize("invalid", [None, False, 17, [], {}, {"username": None}, {"username": True}])
def test_generic_provider_rejects_stale_credential_fields_without_mutation(editor, invalid):
    config, values = editor
    values['accounts'] = [account('future-provider')]
    values['accounts'][0]['fields'] = invalid
    before = deepcopy(config.data)
    with pytest.raises(SettingsValidationError, match='Identifiants de compte indisponibles|Schéma des identifiants modifié'):
        validate(editor, descriptors={'future-provider': descriptor('future-provider')})
    assert config.data == before


def test_generic_provider_descriptor_new_required_credential_fails_closed(editor):
    config, values = editor
    values['accounts'] = [account('future-provider')]
    before = deepcopy(config.data)
    future = descriptor('future-provider')
    future.credential_fields.append(NS(key='second-credential'))
    with pytest.raises(SettingsValidationError, match='Schéma des identifiants modifié'):
        validate(editor, descriptors={'future-provider': future})
    assert config.data == before



@pytest.mark.parametrize("invalid", [None, False, 0, "endpoint", ["endpoint"], [("endpoint", "injected")]])
def test_generic_provider_rejects_untyped_saved_option_snapshots(editor, invalid):
    """#3731: malformed GUI snapshots cannot coerce provider settings."""
    config, values = editor
    values["accounts"] = [account("future-provider")]
    values["accounts"][0]["original_options"] = invalid
    before = deepcopy(config.data)
    with pytest.raises(SettingsValidationError, match="Options du fournisseur invalides"):
        validate(editor, descriptors={"future-provider": descriptor("future-provider")})
    assert config.data == before


def test_generic_provider_preserves_valid_empty_and_unknown_saved_options(editor):
    config, values = editor
    values["accounts"] = [account("future-provider")]
    values["accounts"][0]["original_options"] = {"legacy": "unchanged"}
    before = deepcopy(config.data)
    result = validate(editor, descriptors={"future-provider": descriptor("future-provider")})
    assert result.data["providers"]["accounts"][0]["options"] == {"legacy": "unchanged"}
    assert config.data == before


@pytest.mark.parametrize("invalid", [None, False, 0, "endpoint", ["endpoint"], [("endpoint", "malicious")]])
def test_generic_provider_rejects_stale_option_fields_without_mutation(editor, invalid):
    """#3731: a stale Settings widget must not coerce or crash on option fields."""
    config, values = editor
    values["accounts"] = [account("future-provider")]
    values["accounts"][0]["option_fields"] = invalid
    future = descriptor("future-provider")
    future.account_options = (AccountOptionField("endpoint", "Endpoint"),)
    before = deepcopy(config.data)
    with pytest.raises(SettingsValidationError, match="Schéma des options modifié"):
        validate(editor, descriptors={"future-provider": future})
    assert config.data == before


def test_generic_provider_missing_option_fields_preserves_legacy_saved_options(editor):
    """Existing editors without new descriptor options must not erase saved data."""
    config, values = editor
    values["accounts"] = [account("future-provider")]
    values["accounts"][0]["original_options"] = {"endpoint": "saved", "unknown": "kept"}
    future = descriptor("future-provider")
    future.account_options = (AccountOptionField("endpoint", "Endpoint"),)
    saved = validate(editor, descriptors={"future-provider": future})
    assert saved.data["providers"]["accounts"][0]["options"] == {
        "endpoint": "saved", "unknown": "kept",
    }


def test_invalid_stored_provider_containers_cannot_be_silently_repaired_on_save(editor):
    config, values = editor
    values["accounts"] = [account("future-provider")]
    values["accounts"][0]["invalid_saved_snapshot"] = True
    before = deepcopy(config.data)
    with pytest.raises(SettingsValidationError, match="Données du compte fournisseur invalides"):
        validate(editor, descriptors={"future-provider": descriptor("future-provider")})
    assert config.data == before


def test_valid_provider_snapshot_without_guard_remains_compatible(editor):
    values = editor[1]
    values["accounts"] = [account("future-provider")]
    result = validate(editor, descriptors={"future-provider": descriptor("future-provider")})
    assert result.data["providers"]["accounts"][0]["enabled"] is True


def test_provider_descriptor_removed_credential_field_is_preserved_on_save(editor):
    """#3731: schema evolution must not delete hidden historic credentials."""
    config, values = editor
    values['accounts'] = [account('future-provider')]
    values['accounts'][0]['original_credentials'] = {
        'username': 'old-user', 'retired_token': 'secret-to-keep',
    }
    values['accounts'][0]['fields']['username'] = 'new-user'
    previous = deepcopy(config.data)
    draft = validate(editor, descriptors={'future-provider': descriptor('future-provider')})
    assert draft.data['providers']['accounts'][0]['credentials'] == {
        'username': 'new-user', 'retired_token': 'secret-to-keep',
    }
    assert config.data == previous


def test_provider_descriptor_with_no_credentials_retains_retired_values(editor):
    values = editor[1]
    values['accounts'] = [account('future-provider')]
    values['accounts'][0]['fields'] = {}
    values['accounts'][0]['original_credentials'] = {'retired_token': 'untouched'}
    provider = descriptor('future-provider')
    provider.credential_fields = []
    result = validate(editor, descriptors={'future-provider': provider})
    assert result.data['providers']['accounts'][0]['credentials'] == {
        'retired_token': 'untouched',
    }


@pytest.mark.parametrize('invalid', [None, False, 1, 'secret', ['secret']])
def test_provider_rejects_malformed_historical_credential_snapshot(editor, invalid):
    config, values = editor
    values['accounts'] = [account('future-provider')]
    values['accounts'][0]['original_credentials'] = invalid
    before = deepcopy(config.data)
    with pytest.raises(SettingsValidationError, match='Identifiants historiques invalides'):
        validate(editor, descriptors={'future-provider': descriptor('future-provider')})
    assert config.data == before


def test_provider_account_without_original_credential_snapshot_remains_compatible(editor):
    values = editor[1]
    values['accounts'] = [account('future-provider')]
    result = validate(editor, descriptors={'future-provider': descriptor('future-provider')})
    assert result.data['providers']['accounts'][0]['credentials'] == {
        'username': 'synthetic-user',
    }


def test_unknown_provider_account_extension_fields_survive_settings_save(editor):
    """#3731: descriptor evolution must not erase opaque account-level fields."""
    config, values = editor
    values['accounts'] = [account('future-provider')]
    original = {
        'id': 'source', 'provider': 'future-provider', 'identity_id': 'alice',
        'enabled': False, 'label': 'Old',
        'credentials': {'username': 'old'},
        'options': {'old_setting': 'keep'},
        'source_receipt': {'token_ref': 'opaque'},
        'provider_future': [1, 'unparsed', {'code': 5}],
    }
    values['accounts'][0]['original_account'] = deepcopy(original)
    values['accounts'][0]['original_credentials'] = deepcopy(original['credentials'])
    values['accounts'][0]['original_options'] = deepcopy(original['options'])
    before = deepcopy(config.data)
    result = validate(editor, descriptors={'future-provider': descriptor('future-provider')})
    saved = result.data['providers']['accounts'][0]
    assert saved['source_receipt'] == original['source_receipt']
    assert saved['provider_future'] == original['provider_future']
    assert saved['enabled'] is True
    assert saved['credentials']['username'] == 'synthetic-user'
    assert saved['options'] == original['options']
    assert config.data == before


@pytest.mark.parametrize('invalid', [None, False, 4, 'bad', ['bad']])
def test_provider_rejects_untyped_original_account_snapshot(editor, invalid):
    config, values = editor
    values['accounts'] = [account('future-provider')]
    values['accounts'][0]['original_account'] = invalid
    before = deepcopy(config.data)
    with pytest.raises(SettingsValidationError, match='Compte fournisseur historique invalide'):
        validate(editor, descriptors={'future-provider': descriptor('future-provider')})
    assert config.data == before


def test_new_provider_account_without_original_snapshot_still_works(editor):
    values = editor[1]
    values['accounts'] = [account('future-provider')]
    result = validate(editor, descriptors={'future-provider': descriptor('future-provider')})
    account_saved = result.data['providers']['accounts'][0]
    assert set(account_saved) == {'id', 'provider', 'identity_id', 'label',
                                  'enabled', 'anonymous', 'credentials', 'options'}



@pytest.mark.parametrize("empty", ["", " ", "  \t  "])
def test_required_credential_blocks_new_active_unknown_provider_without_mutation(
    editor, empty,
):
    """#3731: credential required=True is a plugin schema, not a supplier ID."""
    from cifereca.plugin_api import CredentialField

    config, values = editor
    values["accounts"] = [account("provider.future")]
    values["accounts"][0]["fields"] = {"token": empty}
    provider = descriptor("provider.future")
    provider.credential_fields = (
        CredentialField("token", "Jeton du fournisseur", secret=True, required=True),
    )
    before = deepcopy(config.data)
    with pytest.raises(SettingsValidationError, match="Identifiant obligatoire : Jeton du fournisseur"):
        validate(editor, descriptors={"provider.future": provider})
    assert config.data == before
    assert not config.path.exists()


def test_disabled_unknown_provider_can_be_saved_without_required_credentials(editor):
    """A staged disabled source is not silently enabled by validation."""
    from cifereca.plugin_api import CredentialField

    config, values = editor
    values["accounts"] = [account("provider.future")]
    values["accounts"][0]["enabled"] = False
    values["accounts"][0]["fields"] = {"token": ""}
    provider = descriptor("provider.future")
    provider.credential_fields = (
        CredentialField("token", "Jeton", required=True), 
    )
    result = validate(editor, descriptors={"provider.future": provider})
    row = result.data["providers"]["accounts"][0]
    assert row["enabled"] is False
    assert row["credentials"]["token"] == ""
    assert config.provider_accounts() == []


def test_optional_credential_does_not_become_required_for_unknown_provider(editor):
    from cifereca.plugin_api import CredentialField

    values = editor[1]
    values["accounts"] = [account("provider.future")]
    values["accounts"][0]["fields"] = {"optional": ""}
    provider = descriptor("provider.future")
    provider.credential_fields = (
        CredentialField("optional", "Indication", required=False),
    )
    row = validate(editor, descriptors={"provider.future": provider}).data[
        "providers"
    ]["accounts"][0]
    assert row["enabled"] is True
    assert row["credentials"] == {"optional": ""}


def test_unchanged_legacy_empty_credential_survives_unrelated_settings_save(editor):
    """Preserve old incomplete config without silently granting new consent."""
    from cifereca.plugin_api import CredentialField

    config, values = editor
    original = {
        "id": "old", "provider": "provider.future", "identity_id": "alice",
        "enabled": True, "credentials": {"token": ""}, "options": {},
    }
    config.set("providers.accounts", [deepcopy(original)])
    values["accounts"] = [account("provider.future", account_id="old")]
    values["accounts"][0]["fields"] = {"token": ""}
    values["accounts"][0]["original_credentials"] = {"token": ""}
    values["accounts"][0]["original_account"] = deepcopy(original)
    values["identities"][0]["label"] = "Nouvelle étiquette"
    provider = descriptor("provider.future")
    provider.credential_fields = (
        CredentialField("token", "Jeton", required=True),
    )
    draft = validate(editor, descriptors={"provider.future": provider})
    assert draft.data["providers"]["accounts"][0]["credentials"]["token"] == ""
    assert draft.data["providers"]["accounts"][0]["enabled"] is True
    assert config.provider_accounts() == [original]


def test_clearing_required_existing_credential_is_rejected(editor):
    from cifereca.plugin_api import CredentialField

    config, values = editor
    original = {
        "id": "old", "provider": "provider.future",
        "identity_id": "alice", "enabled": True,
        "credentials": {"token": "old-secret"}, "options": {},
    }
    config.set("providers.accounts", [deepcopy(original)])
    values["accounts"] = [account("provider.future", account_id="old")]
    values["accounts"][0]["fields"] = {"token": ""}
    values["accounts"][0]["original_credentials"] = {"token": "old-secret"}
    values["accounts"][0]["original_account"] = deepcopy(original)
    provider = descriptor("provider.future")
    provider.credential_fields = (
        CredentialField("token", "Jeton", required=True),
    )
    with pytest.raises(SettingsValidationError, match="Identifiant obligatoire : Jeton"):
        validate(editor, descriptors={"provider.future": provider})
    assert config.provider_accounts() == [original]


def test_enabling_previously_disabled_account_requires_credential(editor):
    from cifereca.plugin_api import CredentialField

    config, values = editor
    original = {
        "id": "old", "provider": "provider.future",
        "identity_id": "alice", "enabled": False,
        "credentials": {"token": ""}, "options": {},
    }
    config.set("providers.accounts", [deepcopy(original)])
    values["accounts"] = [account("provider.future", account_id="old")]
    values["accounts"][0]["fields"] = {"token": ""}
    values["accounts"][0]["original_credentials"] = {"token": ""}
    values["accounts"][0]["original_account"] = deepcopy(original)
    provider = descriptor("provider.future")
    provider.credential_fields = (
        CredentialField("token", "Jeton", required=True),
    )
    with pytest.raises(SettingsValidationError, match="Identifiant obligatoire : Jeton"):
        validate(editor, descriptors={"provider.future": provider})
    assert config.provider_accounts() == [original]



def test_existing_provider_account_with_blank_identity_cannot_silently_rebind(editor):
    """#3731: blank account identity must never move existing credentials."""
    config, values = editor
    values["identities"].append(dict(
        id="bob", label="Bob", directory="bob", adept_profile="",
        languages="fr", prefer_vo=False,
    ))
    original = dict(
        id="account-bob", provider="provider.future", identity_id="bob",
        enabled=False, credentials={"username": "private-bob"}, options={},
    )
    config.set("providers.accounts", [deepcopy(original)])
    account_editor = account("provider.future", identity="", account_id="account-bob")
    account_editor.update(
        enabled=False, original_account=deepcopy(original),
        original_credentials=deepcopy(original["credentials"]),
    )
    values["accounts"] = [account_editor]
    before = deepcopy(config.data)
    with pytest.raises(SettingsValidationError, match="Identité du compte fournisseur vide"):
        validate(editor, descriptors={"provider.future": descriptor("provider.future")})
    assert config.data == before and not config.path.exists()


def test_existing_provider_account_can_keep_explicit_identity_without_activation(editor):
    config, values = editor
    values["identities"].append(dict(
        id="bob", label="Bob", directory="bob", adept_profile="",
        languages="fr", prefer_vo=False,
    ))
    original = dict(
        id="account-bob", provider="provider.future", identity_id="bob",
        enabled=False, credentials={"username": "private-bob"}, options={},
    )
    config.set("providers.accounts", [deepcopy(original)])
    item = account("provider.future", identity="bob", account_id="account-bob")
    item.update(
        enabled=False, original_account=deepcopy(original),
        original_credentials=deepcopy(original["credentials"]),
        fields={"username": "private-bob"},
    )
    values["accounts"] = [item]
    draft = validate(editor, descriptors={"provider.future": descriptor("provider.future")})
    row, = draft.data["providers"]["accounts"]
    assert row["identity_id"] == "bob" and row["enabled"] is False
    assert row["credentials"]["username"] == "private-bob"
    assert config.provider_accounts() == [original]


def test_new_provider_account_blank_identity_retains_first_identity_default(editor):
    config, values = editor
    values["accounts"] = [account("provider.future", identity="", account_id="new")]
    row, = validate(
        editor, descriptors={"provider.future": descriptor("provider.future")},
    ).data["providers"]["accounts"]
    assert row["identity_id"] == "alice"
    assert config.provider_accounts() == []


@pytest.mark.parametrize("invalid", [None, False, 17, {}, ["alice"]])
def test_invalid_provider_identity_widget_snapshot_fails_closed(editor, invalid):
    config, values = editor
    values["accounts"] = [account("provider.future")]
    values["accounts"][0]["identity"] = invalid
    before = deepcopy(config.data)
    with pytest.raises(SettingsValidationError, match="Identité de compte fournisseur invalide"):
        validate(editor, descriptors={"provider.future": descriptor("provider.future")})
    assert config.data == before and not config.path.exists()



@pytest.mark.parametrize("legacy_owner", [None, 123, True, [], {"bad": "owner"}])
def test_existing_account_malformed_owner_cannot_rebind_to_first_profile(
    editor, legacy_owner,
):
    """Even corrupt persisted owner metadata must not grant a new destination."""
    config, values = editor
    original = dict(
        id="legacy", provider="provider.future",
        identity_id=legacy_owner, enabled=False,
        credentials={"username": "private-saved"}, options={},
    )
    config.set("providers.accounts", [deepcopy(original)])
    item = account("provider.future", identity="", account_id="legacy")
    item.update(
        enabled=False, original_account=deepcopy(original),
        original_credentials=deepcopy(original["credentials"]),
        fields={"username": "private-saved"},
    )
    values["accounts"] = [item]
    before = deepcopy(config.data)
    with pytest.raises(SettingsValidationError, match="Origine du compte fournisseur incohérente"):
        validate(editor, descriptors={"provider.future": descriptor("provider.future")})
    assert config.data == before and not config.path.exists()



@pytest.mark.parametrize("corrupt_owner", [None, 123, True, [], {"bad": "owner"}])
def test_p1_5540_corrupt_saved_owner_rejects_explicit_rebinding(
    editor, corrupt_owner,
):
    """A damaged owner is not an unassigned account available to claim."""
    config, values = editor
    original = dict(
        id="legacy", provider="provider.future", identity_id=corrupt_owner,
        enabled=False, credentials={"username": "private-saved"}, options={},
    )
    config.set("providers.accounts", [deepcopy(original)])
    item = account("provider.future", identity="alice", account_id="legacy")
    item.update(
        enabled=False, original_account=deepcopy(original),
        original_credentials=deepcopy(original["credentials"]),
        fields={"username": "private-saved"},
    )
    values["accounts"] = [item]
    before = deepcopy(config.data)
    with pytest.raises(SettingsValidationError, match="Origine du compte fournisseur"):
        validate(editor, descriptors={"provider.future": descriptor("provider.future")})
    assert config.data == before and not config.path.exists()


def test_p1_existing_account_with_missing_owner_refuses_default_rebind(editor):
    """#3731: missing legacy owner is not consent to move account to Alice."""
    config, values = editor
    values["identities"].append(dict(
        id="bob", label="Bob", directory="bob", adept_profile="",
        languages="fr", prefer_vo=False,
    ))
    saved = {
        "id": "legacy-ownerless", "provider": "provider.future",
        "enabled": False, "credentials": {"username": "secret"},
        "options": {},
    }
    config.set("providers.accounts", [deepcopy(saved)])
    item = account("provider.future", identity="", account_id="legacy-ownerless")
    item.update(
        enabled=False, original_account=deepcopy(saved),
        original_credentials=deepcopy(saved["credentials"]),
        fields={"username": "secret"},
    )
    values["accounts"] = [item]
    before = deepcopy(config.data)
    with pytest.raises(SettingsValidationError, match="Identité du compte fournisseur vide"):
        validate(editor, descriptors={"provider.future": descriptor("provider.future")})
    assert config.data == before and not config.path.exists()


def test_p1_ownerless_legacy_account_requires_explicit_identity_for_repair(editor):
    """Explicitly selecting Bob is not the same as implicit first-profile fallback."""
    config, values = editor
    values["identities"].append(dict(
        id="bob", label="Bob", directory="bob", adept_profile="",
        languages="fr", prefer_vo=False,
    ))
    old = {
        "id": "legacy-ownerless", "provider": "provider.future",
        "enabled": False, "credentials": {"username": "secret"},
        "options": {},
    }
    config.set("providers.accounts", [deepcopy(old)])
    item = account("provider.future", identity="bob", account_id="legacy-ownerless")
    item.update(
        enabled=False, original_account=deepcopy(old),
        original_credentials=deepcopy(old["credentials"]),
        fields={"username": "secret"},
    )
    values["accounts"] = [item]
    planned = validate(editor, descriptors={"provider.future": descriptor("provider.future")})
    row, = planned.data["providers"]["accounts"]
    assert row["identity_id"] == "bob" and row["enabled"] is False
    assert row["credentials"] == {"username": "secret"}
    assert config.provider_accounts() == [old]


def test_p1_legacy_ownerless_account_cannot_rebind_on_unrelated_setting_save(editor):
    config, values = editor
    old = {
        "id": "legacy", "provider": "provider.future",
        "enabled": False, "credentials": {"username": "secret"},
    }
    config.set("providers.accounts", [deepcopy(old)])
    values["identities"][0]["label"] = "Alice updated"
    item = account("provider.future", identity="", account_id="legacy")
    item.update(
        enabled=False, original_account=deepcopy(old),
        original_credentials=deepcopy(old["credentials"]),
        fields={"username": "secret"},
    )
    values["accounts"] = [item]
    before = deepcopy(config.data)
    with pytest.raises(SettingsValidationError, match="Identité du compte fournisseur vide"):
        validate(editor, descriptors={"provider.future": descriptor("provider.future")})
    assert config.data == before



@pytest.mark.parametrize("empty", ["", " ", "  \t "])
def test_disabled_future_provider_accepts_unconfigured_required_option(editor, empty):
    """#3731: staging OFF may be incomplete, without enabling the source."""
    config, values = editor
    values["accounts"] = [account("provider.future")]
    values["accounts"][0]["enabled"] = False
    values["accounts"][0]["option_fields"] = {"endpoint": empty}
    desc = descriptor("provider.future")
    desc.account_options = (AccountOptionField("endpoint", "Portail", required=True),)
    draft = validate(editor, descriptors={"provider.future": desc})
    row, = draft.data["providers"]["accounts"]
    assert row["enabled"] is False
    assert row["options"]["endpoint"] == ""
    assert config.provider_accounts() == [] and not config.path.exists()


def test_enabling_off_account_without_required_option_fails_without_writing(editor):
    config, values = editor
    original = dict(id="saved", provider="provider.future", identity_id="alice",
                    enabled=False, credentials={"username": "existing"}, options={"endpoint": ""})
    config.set("providers.accounts", [deepcopy(original)])
    row = account("provider.future", account_id="saved")
    row.update(
        enabled=True, original_account=deepcopy(original),
        original_credentials=deepcopy(original["credentials"]),
        original_options=deepcopy(original["options"]),
        option_fields={"endpoint": ""},
    )
    values["accounts"] = [row]
    desc = descriptor("provider.future")
    desc.account_options = (AccountOptionField("endpoint", "Portail", required=True),)
    before = deepcopy(config.data)
    with pytest.raises(SettingsValidationError, match="Option obligatoire : Portail"):
        validate(editor, descriptors={"provider.future": desc})
    assert config.data == before and not config.path.exists()


def test_existing_incomplete_required_option_survives_unrelated_settings_save(editor):
    config, values = editor
    original = dict(id="saved", provider="provider.future", identity_id="alice",
                    enabled=True, credentials={"username": "existing"}, options={"endpoint": ""})
    config.set("providers.accounts", [deepcopy(original)])
    row = account("provider.future", account_id="saved")
    row.update(
        enabled=True, original_account=deepcopy(original),
        original_credentials=deepcopy(original["credentials"]),
        original_options=deepcopy(original["options"]),
        option_fields={"endpoint": ""},
    )
    values["accounts"] = [row]
    values["identities"][0]["label"] = "Autre libellé"
    desc = descriptor("provider.future")
    desc.account_options = (AccountOptionField("endpoint", "Portail", required=True),)
    draft = validate(editor, descriptors={"provider.future": desc})
    saved, = draft.data["providers"]["accounts"]
    assert saved["enabled"] is True and saved["options"]["endpoint"] == ""
    assert config.provider_accounts() == [original]
    assert not config.path.exists()


@pytest.mark.parametrize("prior", [None, False, "", 0, ["PRIVATE"]])
def test_stale_editor_cannot_activate_missing_required_future_option(editor, prior):
    """Required schema appearing after GTK render must not be bypassed."""
    config, values = editor
    item = account("provider.future")
    item["option_fields"] = {}
    item["original_options"] = {} if prior is None else {"endpoint": prior}
    values["accounts"] = [item]
    desc = descriptor("provider.future")
    desc.account_options = (AccountOptionField("endpoint", "Portail", required=True),)
    before = deepcopy(config.data)
    with pytest.raises(SettingsValidationError, match="Schéma des options modifié"):
        validate(editor, descriptors={"provider.future": desc})
    assert config.data == before and not config.path.exists()


def test_legacy_editor_preserves_proven_existing_required_option(editor):
    config, values = editor
    item = account("provider.future")
    item["option_fields"] = {}
    item["original_options"] = {"endpoint": "https://provider.example"}
    values["accounts"] = [item]
    desc = descriptor("provider.future")
    desc.account_options = (AccountOptionField("endpoint", "Portail", required=True),)
    saved, = validate(editor, descriptors={"provider.future": desc}).data["providers"]["accounts"]
    assert saved["options"] == {"endpoint": "https://provider.example"}
    assert config.provider_accounts() == []


def test_stale_editor_can_keep_missing_required_option_when_source_is_disabled(editor):
    values = editor[1]
    item = account("provider.future")
    item["enabled"] = False
    item["option_fields"] = {}
    values["accounts"] = [item]
    desc = descriptor("provider.future")
    desc.account_options = (AccountOptionField("endpoint", "Portail", required=True),)
    saved, = validate(editor, descriptors={"provider.future": desc}).data["providers"]["accounts"]
    assert saved["enabled"] is False and "endpoint" not in saved["options"]


def test_clearing_required_option_of_active_account_is_rejected(editor):
    config, values = editor
    original = dict(id="saved", provider="provider.future", identity_id="alice",
                    enabled=True, credentials={"username": "existing"},
                    options={"endpoint": "https://provider.example"})
    config.set("providers.accounts", [deepcopy(original)])
    row = account("provider.future", account_id="saved")
    row.update(
        enabled=True, original_account=deepcopy(original),
        original_credentials=deepcopy(original["credentials"]),
        original_options=deepcopy(original["options"]),
        option_fields={"endpoint": ""},
    )
    values["accounts"] = [row]
    desc = descriptor("provider.future")
    desc.account_options = (AccountOptionField("endpoint", "Portail", required=True),)
    before = deepcopy(config.data)
    with pytest.raises(SettingsValidationError, match="Option obligatoire : Portail"):
        validate(editor, descriptors={"provider.future": desc})
    assert config.data == before and not config.path.exists()



@pytest.mark.parametrize("invalid", [None, False, 42, "not-a-dict", ["account"], ("account",)])
def test_stale_provider_account_row_is_a_validation_error_not_crash(editor, invalid):
    config, values = editor
    values["accounts"] = [invalid]
    before = deepcopy(config.data)
    with pytest.raises(SettingsValidationError, match="Compte fournisseur invalide"):
        validate(editor, descriptors={"provider.future": descriptor("provider.future")})
    assert config.data == before and not config.path.exists()


@pytest.mark.parametrize("invalid", [False, 17, [], {}, None, " ", "\t"])
def test_stale_provider_account_id_never_coerces_to_a_routable_id(editor, invalid):
    config, values = editor
    item = account("provider.future")
    item["id"] = invalid
    values["accounts"] = [item]
    before = deepcopy(config.data)
    with pytest.raises(SettingsValidationError, match="Identifiant de compte fournisseur vide ou dupliqué"):
        validate(editor, descriptors={"provider.future": descriptor("provider.future")})
    assert config.data == before and not config.path.exists()


@pytest.mark.parametrize("invalid", [None, False, 42, [], {}, {"provider": "provider.future"}, ""])
def test_invalid_provider_selector_fails_closed_without_python_type_error(editor, invalid):
    config, values = editor
    item = account("provider.future")
    item["provider"] = invalid
    values["accounts"] = [item]
    before = deepcopy(config.data)
    with pytest.raises(SettingsValidationError, match="Fournisseur indisponible"):
        validate(editor, descriptors={"provider.future": descriptor("provider.future")})
    assert config.data == before and not config.path.exists()


@pytest.mark.parametrize("invalid", [None, False, 12, ["PRIVATE"], {"bad": "name"}])
def test_invalid_provider_account_label_fails_closed(editor, invalid):
    config, values = editor
    item = account("provider.future")
    item["label"] = invalid
    values["accounts"] = [item]
    before = deepcopy(config.data)
    with pytest.raises(SettingsValidationError, match="Libellé de compte fournisseur invalide"):
        validate(editor, descriptors={"provider.future": descriptor("provider.future")})
    assert config.data == before and not config.path.exists()


def test_provider_account_valid_id_and_label_preserved_without_rebinding(editor):
    config, values = editor
    item = account("provider.future", account_id="source-012")
    item["label"] = "Fournisseur fictif"
    values["accounts"] = [item]
    before = deepcopy(config.data)
    draft = validate(editor, descriptors={"provider.future": descriptor("provider.future")})
    row, = draft.data["providers"]["accounts"]
    assert row["id"] == "source-012"
    assert row["provider"] == "provider.future"
    assert row["label"] == "Fournisseur fictif"
    assert row["identity_id"] == "alice"
    assert config.data == before and not config.path.exists()



@pytest.mark.parametrize("malformed", ["false", "true", 1, 0, None, [], {}, ["delete"]])
def test_provider_account_delete_flag_must_be_exact_bool(editor, malformed):
    """A truthy string such as 'false' must never remove a saved account."""
    config, values = editor
    prior = dict(
        id="original", provider="provider.future", identity_id="alice",
        enabled=False, credentials={"username": "original-user"}, options={},
    )
    config.set("providers.accounts", [deepcopy(prior)])
    item = account("provider.future", account_id="original")
    item["deleted"] = malformed
    values["accounts"] = [item]
    before = deepcopy(config.data)
    with pytest.raises(SettingsValidationError, match="Suppression de compte fournisseur invalide"):
        validate(editor, descriptors={"provider.future": descriptor("provider.future")})
    assert config.data == before and not config.path.exists()


def test_provider_account_deletion_requires_explicit_true_and_does_not_write(editor):
    config, values = editor
    prior = dict(
        id="original", provider="provider.future", identity_id="alice",
        enabled=False, credentials={"username": "original-user"}, options={},
    )
    config.set("providers.accounts", [deepcopy(prior)])
    item = account("provider.future", account_id="original")
    item["deleted"] = True
    values["accounts"] = [item]
    draft = validate(editor, descriptors={"provider.future": descriptor("provider.future")})
    assert draft.data["providers"]["accounts"] == []
    assert config.provider_accounts() == [prior]
    assert not config.path.exists()



@pytest.mark.parametrize("bad_flag", ["false", "true", 1, 0, None, [], {}])
def test_identity_delete_requires_literal_bool_not_truthiness(editor, bad_flag):
    """A false-looking string must never drop an existing identity on Save."""
    config, values = editor
    values["identities"].append(dict(
        id="bob", label="Bob", directory="bob", adept_profile="",
        languages="fr", prefer_vo=False,
    ))
    values["identities"][0]["deleted"] = bad_flag
    before = deepcopy(config.data)
    with pytest.raises(SettingsValidationError, match="Suppression d’identité invalide"):
        validate(editor)
    assert config.data == before and not config.path.exists()


@pytest.mark.parametrize("invalid_row", [None, 1, False, "invalid", ["alice"]])
def test_malformed_identity_editor_is_a_validation_error(editor, invalid_row):
    config, values = editor
    values["identities"] = [invalid_row]
    before = deepcopy(config.data)
    with pytest.raises(SettingsValidationError, match="Éditeur d’identité invalide"):
        validate(editor)
    assert config.data == before and not config.path.exists()


@pytest.mark.parametrize("invalid_id", [None, 1, False, ["alice"], {"id": "alice"}])
def test_invalid_identity_id_type_is_not_coerced_on_save(editor, invalid_id):
    config, values = editor
    values["identities"][0]["id"] = invalid_id
    before = deepcopy(config.data)
    with pytest.raises(SettingsValidationError, match="Identité invalide"):
        validate(editor)
    assert config.data == before and not config.path.exists()



@pytest.mark.parametrize("field", ["directory", "label", "adept_profile", "languages"])
@pytest.mark.parametrize("invalid", [None, False, 42, [], {"bad": "value"}])
def test_malformed_identity_text_field_rejected_without_mutation(
    editor, field, invalid,
):
    config, values = editor
    values["identities"][0][field] = invalid
    before = deepcopy(config.data)
    with pytest.raises(SettingsValidationError, match="Champs d’identité invalides"):
        validate(editor)
    assert config.data == before and not config.path.exists()


@pytest.mark.parametrize("invalid", [None, 0, 1, "false", "true", [], {}])
def test_malformed_identity_language_preference_cannot_coerce_to_true(
    editor, invalid,
):
    config, values = editor
    values["identities"][0]["prefer_vo"] = invalid
    before = deepcopy(config.data)
    with pytest.raises(SettingsValidationError, match="Préférence de langue invalide"):
        validate(editor)
    assert config.data == before and not config.path.exists()


def test_valid_identity_language_preference_false_remains_false(editor):
    config, values = editor
    values["identities"][0]["prefer_vo"] = False
    before = deepcopy(config.data)
    draft = validate(editor)
    assert draft.data["identities"][0]["preferences"]["prefer_original_language"] is False
    assert config.data == before and not config.path.exists()



@pytest.mark.parametrize("invalid", [
    None, False, 0, "", "alice", {}, {"0": {"id": "alice"}}, set(),
])
def test_invalid_identity_collection_refuses_draft_before_any_account_change(
    editor, invalid,
):
    config, values = editor
    values["identities"] = invalid
    before = deepcopy(config.data)
    with pytest.raises(SettingsValidationError, match="Liste d’identités invalide"):
        validate(editor)
    assert config.data == before and not config.path.exists()


@pytest.mark.parametrize("invalid", [
    None, False, 0, "", {}, {"account-id": {"id": "account-id"}}, set(),
])
def test_invalid_accounts_collection_never_drops_saved_provider_accounts(
    editor, invalid,
):
    config, values = editor
    old = dict(
        id="existing", provider="provider.future", identity_id="alice",
        label="Compte", enabled=False,
        credentials={"username": "historic"}, options={"opaque": 1},
    )
    config.set("providers.accounts", [deepcopy(old)])
    values["accounts"] = invalid
    before = deepcopy(config.data)
    with pytest.raises(SettingsValidationError, match="Liste de comptes fournisseurs invalide"):
        validate(editor, descriptors={"provider.future": descriptor("provider.future")})
    assert config.data == before and not config.path.exists()
    assert config.provider_accounts() == [old]


def test_tuple_editor_collections_remain_compatible_with_valid_snapshots(editor):
    config, values = editor
    values["identities"] = tuple(values["identities"])
    values["accounts"] = (account("provider.future"),)
    draft = validate(editor, descriptors={"provider.future": descriptor("provider.future")})
    assert draft.data["identities"][0]["id"] == "alice"
    assert draft.data["providers"]["accounts"][0]["id"] == "source"
    assert config.provider_accounts() == [] and not config.path.exists()
@pytest.mark.parametrize("field", [
    "library_directory", "download_command", "post_download_command",
    "download_directory", "ebook_directory", "audiobook_directory",
])
@pytest.mark.parametrize("invalid", [None, False, 24, [], {"wrong": "value"}])
def test_untyped_global_download_widget_refused_without_mutation(editor, field, invalid):
    config, values = editor
    values[field] = invalid
    before = deepcopy(config.data)
    with pytest.raises(SettingsValidationError, match="Paramètres de répertoire ou de téléchargement invalides"):
        validate(editor)
    assert config.data == before and not config.path.exists()


@pytest.mark.parametrize("obsolete", [None, 0, 1, "false", "true", [], {}])
def test_retired_experimental_widget_is_ignored_without_rewriting_stored_flag(editor, obsolete):
    config, values = editor
    values["experimental_actions"] = obsolete
    config.set("experimental_actions", True)
    before = deepcopy(config.data)
    draft = validate(editor)
    assert draft.data["experimental_actions"] is True
    assert config.data == before and not config.path.exists()


@pytest.mark.parametrize("bad_levels,bad_index", [
    ([], 0), (None, 0), ("normal", 0), (["normal"], True),
    (["normal"], -1), (["normal"], 1), (["normal"], "0"),
    (["normal", None], 0),
])
def test_stale_diagnostics_selection_is_non_mutating_validation_error(
    editor, bad_levels, bad_index,
):
    config, values = editor
    values["levels"] = bad_levels
    values["diagnostics_level_index"] = bad_index
    before = deepcopy(config.data)
    with pytest.raises(SettingsValidationError, match="Niveau de diagnostic invalide"):
        validate(editor)
    assert config.data == before and not config.path.exists()


@pytest.mark.parametrize("invalid", [
    None, False, 0, "provider.future", [], {"provider.future": None},
    {"provider.future": []}, {12: {}},
    {"provider.future": {"directory": "", "ebook": "", "audiobook": "",
                          "command": None, "post": ""}},
])
def test_untyped_provider_download_snapshot_refused_without_mutation(editor, invalid):
    config, values = editor
    values["provider_downloads"] = invalid
    before = deepcopy(config.data)
    with pytest.raises(SettingsValidationError, match="Réglages de téléchargement fournisseur invalides"):
        validate(editor)
    assert config.data == before and not config.path.exists()


def test_valid_download_and_diagnostics_snapshot_preserves_current_behavior(editor):
    config, values = editor
    values["experimental_actions"] = False
    values["diagnostics_level_index"] = 2
    values["provider_downloads"] = {
        "future-provider": dict(directory="books", ebook="epub", audiobook="audio",
                                command="tool --safe", post="")
    }
    before = deepcopy(config.data)
    draft = validate(editor)
    assert draft.data["diagnostics"]["level"] == "verbose"
    assert "experimental_actions" not in draft.data
    assert draft.data["providers"]["settings"]["future-provider"]["downloads"]["command"] == [
        "tool", "--safe",
    ]
    assert config.data == before and not config.path.exists()


@pytest.mark.parametrize("invalid", [None, True, False, 42, [], {}, ("source",)])
def test_p1_malformed_provider_account_id_is_not_coerced(editor, invalid):
    config, values = editor
    item = account("provider.future")
    item["id"] = invalid
    values["accounts"] = [item]
    before = deepcopy(config.data)
    with pytest.raises(SettingsValidationError, match="Identifiant de compte fournisseur"):
        validate(editor, descriptors={"provider.future": descriptor("provider.future")})
    assert config.data == before and not config.path.exists()


@pytest.mark.parametrize("invalid", [None, True, 3, [], {}, ("provider.future",)])
def test_p1_malformed_provider_slug_never_reaches_descriptor_lookup(editor, invalid):
    config, values = editor
    item = account("provider.future")
    item["provider"] = invalid
    values["accounts"] = [item]
    before = deepcopy(config.data)
    with pytest.raises(SettingsValidationError, match="Fournisseur indisponible"):
        validate(editor, descriptors={"provider.future": descriptor("provider.future")})
    assert config.data == before and not config.path.exists()


@pytest.mark.parametrize("invalid", [None, True, 2, [], {}])
def test_p1_malformed_account_label_does_not_turn_into_saved_text(editor, invalid):
    config, values = editor
    item = account("provider.future")
    item["label"] = invalid
    values["accounts"] = [item]
    before = deepcopy(config.data)
    with pytest.raises(SettingsValidationError, match="Libellé de compte fournisseur invalide"):
        validate(editor, descriptors={"provider.future": descriptor("provider.future")})
    assert config.data == before and not config.path.exists()


@pytest.mark.parametrize("invalid", [None, 4, [], "yes"])
def test_p1_untyped_account_deletion_flag_is_not_accepted(editor, invalid):
    config, values = editor
    item = account("provider.future")
    item["deleted"] = invalid
    values["accounts"] = [item]
    before = deepcopy(config.data)
    with pytest.raises(SettingsValidationError, match="Suppression de compte fournisseur invalide"):
        validate(editor, descriptors={"provider.future": descriptor("provider.future")})
    assert config.data == before and not config.path.exists()


@pytest.mark.parametrize("invalid", [None, True, 4, [], "source"])
def test_p1_untyped_account_editor_is_rejected_without_traceback(editor, invalid):
    config, values = editor
    values["accounts"] = [invalid]
    before = deepcopy(config.data)
    with pytest.raises(SettingsValidationError, match="Compte fournisseur invalide"):
        validate(editor)
    assert config.data == before and not config.path.exists()


def test_p1_valid_existing_and_new_account_keys_remain_exact(editor):
    config, values = editor
    values["accounts"] = [account("provider.future", account_id="source-explicit")]
    row, = validate(
        editor, descriptors={"provider.future": descriptor("provider.future")},
    ).data["providers"]["accounts"]
    assert row["id"] == "source-explicit"
    assert row["provider"] == "provider.future"
    assert row["label"] == "provider.future"
    assert row["enabled"] is True



@pytest.mark.parametrize(("kind", "invalid"), [
    ("credential", 42), ("option", {"not": "text"}),
])
def test_declared_corrupt_provider_setting_cannot_be_replaced_by_unrelated_save(
    editor, kind, invalid,
):
    """#3731: GTK's invalid saved snapshot blocks a general Settings commit."""
    from tests.test_core_ui_1127_provider_account_editor import _render, _url_option

    config, values = editor
    saved = {
        "id": "source", "provider": "provider.future",
        "enabled": False, "identity_id": "alice",
        "credentials": {"username": invalid if kind == "credential" else "valid"},
        "options": {"endpoint": invalid if kind == "option" else "https://saved.invalid"},
    }
    config.set("providers.accounts", [saved])
    previous = deepcopy(config.data)
    provider = descriptor("provider.future")
    provider.account_options = (
        AccountOptionField("endpoint", "Endpoint", default="https://default.invalid"),
    )
    row, _, _, _ = _render(
        "provider.future", data=saved,
        descriptor_fields=[NS(key="username", label="User", secret=False)],
        descriptor_options=[_url_option("endpoint", "Endpoint", "https://default.invalid")],
    )
    values["identities"][0]["label"] = "Changed in another section"
    values["accounts"] = [{
        "id": row["id"], "provider": row["provider"],
        "label": row["label"].text, "identity": row["identity"].text,
        "enabled": row["enabled"].active,
        "fields": {key: widget.text for key, widget in row["fields"].items()},
        "option_fields": {
            key: widget.text for key, widget in row["option_fields"].items()
        },
        "original_account": row["original_account"],
        "original_credentials": row["original_credentials"],
        "original_options": row["original_options"],
        "invalid_saved_snapshot": row["invalid_saved_snapshot"],
    }]
    assert row["invalid_saved_snapshot"] is True
    with pytest.raises(SettingsValidationError, match="Données du compte fournisseur invalides"):
        validate(editor, descriptors={"provider.future": provider})
    assert config.data == previous
    assert not config.path.exists()



@pytest.mark.parametrize(("kind", "invalid"), [
    ("credential", None), ("credential", 7), ("credential", ["synthetic"]),
    ("option", None), ("option", True), ("option", {"value": "synthetic"}),
])
def test_p1_synthetic_snapshot_cannot_replace_corrupt_declared_text(
    editor, kind, invalid,
):
    """#3731: validation remains safe even when the GTK invalid flag is absent."""
    config, values = editor
    row = account("provider.future")
    row["enabled"] = False
    row["original_credentials"] = {
        "username": invalid if kind == "credential" else "valid"
    }
    row["original_options"] = {
        "endpoint": invalid if kind == "option" else "https://valid.invalid"
    }
    row["option_fields"] = {"endpoint": "https://default.invalid"}
    # Deliberately no invalid_saved_snapshot: direct or stale programmatic input.
    values["accounts"] = [row]
    provider = descriptor("provider.future")
    provider.account_options = (
        AccountOptionField("endpoint", "Endpoint", default="https://default.invalid"),
    )
    original = deepcopy(config.data)
    with pytest.raises(
        SettingsValidationError,
        match="Identifiants historiques invalides" if kind == "credential"
              else "Options du fournisseur invalides",
    ):
        validate(editor, descriptors={"provider.future": provider})
    assert config.data == original
    assert not config.path.exists()


# P1 #4065 — advisory integer option (reuses same isolated test fixtures).
LIMIT = AccountOptionField(
    "manual_loan_limit", "Maximum d’emprunts (valeur personnelle)",
    default="4", value_type="unsigned_integer",
    min_value=0, max_value=99,
)


@pytest.mark.parametrize("value", ["0", "1", "4", "50", "99"])
def test_valid_advisory_bnf_limit_preserves_other_account_options(editor, value):
    config, values = editor
    before = deepcopy(config.data)
    provider = descriptor("bnf-pret")
    provider.account_options = (LIMIT,)
    row = account("bnf-pret")
    row["original_options"] = {"opaque_future_field": {"unchanged": True}}
    row["option_fields"] = {"manual_loan_limit": value}
    values["accounts"] = [row]
    saved = validate(editor, descriptors={"bnf-pret": provider})
    assert config.data == before
    options = saved.data["providers"]["accounts"][0]["options"]
    assert options["manual_loan_limit"] == value
    assert options["opaque_future_field"] == {"unchanged": True}


@pytest.mark.parametrize("invalid", [
    "", " 4", "4 ", "04", "000", "-1", "+4", "1.0", "1e1",
    "100", "999", "0x4", "true", None, True, False, 4, {}, [],
])
def test_invalid_advisory_limit_rejected_without_silent_default(editor, invalid):
    config, values = editor
    original = deepcopy(config.data)
    provider = descriptor("bnf-pret")
    provider.account_options = (LIMIT,)
    row = account("bnf-pret")
    row["option_fields"] = {"manual_loan_limit": invalid}
    values["accounts"] = [row]
    with pytest.raises(SettingsValidationError):
        validate(editor, descriptors={"bnf-pret": provider})
    assert config.data == original


def test_missing_option_in_old_editor_never_grants_or_invents_a_quota(editor):
    provider = descriptor("bnf-pret")
    provider.account_options = (LIMIT,)
    row = account("bnf-pret")
    row["option_fields"] = {}  # A legacy editor did not know the new field.
    editor[1]["accounts"] = [row]
    result = validate(editor, descriptors={"bnf-pret": provider})
    assert "manual_loan_limit" not in result.data["providers"]["accounts"][0]["options"]

def test_paris_primary_selection_is_exact_scoped_and_roundtrips(editor):
    config, values = editor
    values["identities"][0]["primary_paris_connection_id"] = "paris-main"
    values["accounts"] = [
        account("paris", account_id="paris-main"),
        account("paris", account_id="paris-secondary"),
    ]
    before = deepcopy(config.data)
    draft = validate(editor, descriptors={"paris": source_selection_descriptor("paris")})
    assert draft.data["identities"][0]["primary_paris_connection_id"] == "paris-main"
    assert len(draft.data["providers"]["accounts"]) == 2
    assert config.data == before
    assert not config.path.exists()


@pytest.mark.parametrize("invalid_case", (
    "unbound", "wrong_identity", "disabled", "wrong_provider", "duplicate",
))
def test_paris_primary_rejects_stale_or_cross_identity_account(editor, invalid_case):
    config, values = editor
    values["identities"][0]["primary_paris_connection_id"] = "paris-main"
    first = account("paris", account_id="paris-main")
    second = account("paris", account_id="paris-secondary")
    if invalid_case == "unbound":
        first["id"] = "unrelated"
    if invalid_case == "wrong_identity":
        values["identities"].append(dict(
            id="bob", label="Bob", directory="bob", adept_profile="",
            languages="fr", prefer_vo=False,
        ))
        first["identity"] = "bob"
    if invalid_case == "disabled":
        first["enabled"] = False
    if invalid_case == "wrong_provider":
        first["provider"] = "other"
    if invalid_case == "duplicate":
        second["id"] = "paris-main"
    values["accounts"] = [first, second]
    before = deepcopy(config.data)
    with pytest.raises(SettingsValidationError):
        validate(editor, descriptors={
            "paris": source_selection_descriptor("paris"), "other": descriptor("other"),
        })
    assert config.data == before
    assert not config.path.exists()


def test_primary_selection_accepts_only_declared_provider_contract(editor):
    """A synthetic provider can own the key; the brand is not chosen by CoreUI."""
    config, values = editor
    key = "primary_paris_connection_id"  # Historical persisted ABI only.
    values["identities"][0][key] = "source-a"
    values["accounts"] = [account("synthetic-lender", account_id="source-a")]
    before = deepcopy(config.data)
    provider = source_selection_descriptor("synthetic-lender")
    draft = validate(editor, descriptors={"synthetic-lender": provider})
    assert draft.data["identities"][0][key] == "source-a"
    assert config.data == before and not config.path.exists()


@pytest.mark.parametrize("policy", (
    None, NS(source_selection_key="different_key"),
    NS(source_selection_key=["primary_paris_connection_id"]),
))
def test_primary_selection_fails_closed_without_exact_contract(editor, policy):
    config, values = editor
    values["identities"][0]["primary_paris_connection_id"] = "source-a"
    values["accounts"] = [account("synthetic-lender", account_id="source-a")]
    provider = descriptor("synthetic-lender")
    provider.manual_borrow_policy = policy
    before = deepcopy(config.data)
    with pytest.raises(SettingsValidationError, match="non déclarée"):
        validate(editor, descriptors={"synthetic-lender": provider})
    assert config.data == before and not config.path.exists()


def test_untyped_persisted_primary_id_never_becomes_a_plausible_saved_binding(editor):
    config, values = editor
    config.set("identities", [{
        "id": "alice", "directory_name": "alice",
        "primary_paris_connection_id": True,
    }])
    values["identities"][0]["primary_paris_connection_id"] = ""
    before = deepcopy(config.data)
    with pytest.raises(SettingsValidationError, match="historique invalide"):
        validate(editor)
    assert config.data == before


def test_empty_primary_remains_optional_for_single_connection_legacy(editor):
    draft = validate(editor)
    assert "primary_paris_connection_id" not in draft.data["identities"][0]


def test_adept_source_pair_is_saved_exact_without_provider_guess_or_legacy_writer(editor):
    config, values = editor
    before = deepcopy(config.data)
    values["identities"][0].update(
        adept_source_provider_id="future-library",
        adept_source_connection_id="alice-reader",
    )
    draft = validate(editor)
    saved = draft.data["identities"][0]
    assert saved["adept_source_provider_id"] == "future-library"
    assert saved["adept_source_connection_id"] == "alice-reader"
    assert "primary_paris_connection_id" not in saved
    assert config.data == before
    # Headless callers missing the new widgets retain the exact persisted pair.
    config.set("identities", [
        dict(id="alice", directory_name="alice",
             adept_source_provider_id="future-library",
             adept_source_connection_id="alice-reader"),
    ])
    values["identities"][0].pop("adept_source_provider_id")
    values["identities"][0].pop("adept_source_connection_id")
    retained = validate(editor).data["identities"][0]
    assert retained["adept_source_provider_id"] == "future-library"
    assert retained["adept_source_connection_id"] == "alice-reader"


@pytest.mark.parametrize(("provider", "connection"), [
    ("future-library", ""),
    ("", "alice-reader"),
    ("Future-Library", "alice-reader"),
    ("future-library", " reader "),
    ("future-library", "reader\nother"),
    (True, "alice-reader"),
    ("future-library", 123),
    ("future-library", "x" * 257),
])
def test_adept_source_pair_invalid_draft_cannot_be_committed(
    editor, provider, connection,
):
    config, values = editor
    before = deepcopy(config.data)
    values["identities"][0].update(
        adept_source_provider_id=provider,
        adept_source_connection_id=connection,
    )
    with pytest.raises(SettingsValidationError, match="Source ADEPT"):
        validate(editor)
    assert config.data == before


def test_corrupt_saved_adept_source_pair_refuses_unrelated_settings_save(editor):
    config, values = editor
    config.set("identities", [
        dict(id="alice", directory_name="alice",
             adept_source_provider_id={"provider": "PRIVATE"},
             adept_source_connection_id="old-reader"),
    ])
    before = deepcopy(config.data)
    values["identities"][0]["label"] = "Unrelated"
    with pytest.raises(SettingsValidationError, match="Source ADEPT historique"):
        validate(editor)
    assert config.data == before


def test_clearing_saved_explicit_adept_source_never_resurrects_legacy_paris(editor):
    """Clearing a chosen future source is a revocation, not fallback to Paris."""
    from cifereca.gui.settings_editor_actions import (
        _saved_adept_status, _selected_adept_source,
    )
    config, values = editor
    config.set("identities", [
        dict(
            id="alice", directory_name="alice",
            primary_paris_connection_id="paris-legacy",
            adept_source_provider_id="future-library",
            adept_source_connection_id="future-reader",
        ),
    ])
    before = deepcopy(config.data)
    values["identities"][0].update(
        primary_paris_connection_id="paris-legacy",
        adept_source_provider_id="",
        adept_source_connection_id="",
    )
    values["accounts"] = [account("paris", account_id="paris-legacy")]
    draft = validate(editor, descriptors={
        "paris": source_selection_descriptor("paris"),
    })
    saved = draft.data["identities"][0]
    assert saved["primary_paris_connection_id"] == "paris-legacy"
    # Both blank fields are retained: explicit-source absence is NOT the
    # same as revocation of an already configured explicit source.
    assert "adept_source_provider_id" in saved
    assert "adept_source_connection_id" in saved
    assert saved["adept_source_provider_id"] == ""
    assert saved["adept_source_connection_id"] == ""
    assert _selected_adept_source(saved) == (True, None, None)

    class Core:
        def normal_source_adept_status(self, *_args, **_kwargs):
            raise AssertionError("cleared source reactivated historical Paris")

    status = _saved_adept_status(Core(), "alice", saved)
    assert status["status"] == "to_configure"
    assert status["reason"] == "invalid_source_descriptor"
    assert config.data == before

    # The tombstone is not merely a transient draft flag: a real Save +
    # Config reload must not erase it and resurrect the old Paris source.
    config.data = deepcopy(draft.data)
    config.save()
    reopened = Config(config.path)
    restored = reopened.identity("alice")
    assert restored["adept_source_provider_id"] == ""
    assert restored["adept_source_connection_id"] == ""
    assert _selected_adept_source(restored) == (True, None, None)


def test_untouched_legacy_paris_identity_remains_readable_without_new_pair(editor):
    from cifereca.gui.settings_editor_actions import _selected_adept_source
    from cifereca.providers.base import CredentialField, ManualBorrowPolicy

    config, values = editor
    config.set("identities", [
        dict(id="alice", directory_name="alice",
             primary_paris_connection_id="paris-legacy"),
    ])
    values["identities"][0].update(
        primary_paris_connection_id="paris-legacy",
        # The live widgets are empty for never-upgraded identities.
        adept_source_provider_id="",
        adept_source_connection_id="",
    )
    values["accounts"] = [account("paris", account_id="paris-legacy")]
    descriptors = {"paris": ProviderDescriptor(
        id="paris", display_name="Fixture", description="Synthetic lender",
        state="ready", capabilities=ProviderCapabilities(borrow=True),
        credential_fields=(CredentialField("username", "User"),),
        manual_borrow_policy=ManualBorrowPolicy(
            docbase="FIXTURE", primary_borrower_id="",
            source_selection_key="primary_paris_connection_id",
            verification="provider_observed",
        ),
    )}
    saved = validate(editor, descriptors=descriptors).data["identities"][0]
    assert saved["primary_paris_connection_id"] == "paris-legacy"
    assert "adept_source_provider_id" not in saved
    assert "adept_source_connection_id" not in saved
    assert _selected_adept_source(saved, descriptors) == (False, "paris", "paris-legacy")
    assert _selected_adept_source(saved, {}) == (False, None, None)


def test_preexisting_half_empty_adept_source_marker_stays_fail_closed_on_save(editor):
    from cifereca.gui.settings_editor_actions import _selected_adept_source

    config, values = editor
    # A prior version can have one empty marker. An unrelated Settings save
    # must not erase it and thereby turn on a legacy Paris selection.
    config.set("identities", [
        dict(id="alice", directory_name="alice",
             primary_paris_connection_id="paris-legacy",
             adept_source_provider_id=""),
    ])
    values["accounts"] = [account("paris", account_id="paris-legacy")]
    saved = validate(editor, descriptors={
        "paris": source_selection_descriptor("paris"),
    }).data["identities"][0]
    assert saved["adept_source_provider_id"] == ""
    assert saved["adept_source_connection_id"] == ""
    assert _selected_adept_source(saved) == (True, None, None)


def test_sso_and_authenticated_sources_without_credential_fields_are_not_anonymous(editor):
    """A zero-field SSO account must not be published as a public identity."""
    _config, values = editor
    descriptors = {
        "sso": ProviderDescriptor(
            id="sso", display_name="SSO synthétique", description="test", state="ready",
            capabilities=ProviderCapabilities(authentication=True),
            interactive_authentication=True,
            credential_fields=(),
        ),
        "private-option": ProviderDescriptor(
            id="private-option", display_name="Identité privée", description="test", state="ready",
            capabilities=ProviderCapabilities(authentication=True),
            credential_fields=(),
        ),
        "local-public": ProviderDescriptor(
            id="local-public", display_name="Source anonyme historique",
            description="test", state="ready", capabilities=ProviderCapabilities(),
            credential_fields=(),
        ),
    }
    values["accounts"] = [
        dict(
            id=provider + "-a", provider=provider, identity="alice",
            enabled=True, label="", fields={}, option_fields={},
            original_credentials={}, original_options={}, original_account={},
            scoped_option_fields={},
        )
        for provider in descriptors
    ]
    draft = validate(editor, descriptors=descriptors)
    rows = {row["provider"]: row for row in draft.data["providers"]["accounts"]}
    assert rows["sso"]["anonymous"] is False
    assert rows["private-option"]["anonymous"] is False
    assert rows["local-public"]["anonymous"] is True  # existing legacy contract
    assert all(row["identity_id"] == "alice" for row in rows.values())
    assert all(row["credentials"] == {} for row in rows.values())
    assert not _config.path.exists()


def test_legacy_remote_save_uses_destination_bound_profile(editor):
    from cifereca.core.llm_profiles import selected_settings

    config, values = editor
    values['ai'] = dict(enabled=True, endpoint='https://example.invalid/v1/chat/completions',
                        model='synthetic', allow_remote=True, api_key_env='SYNTHETIC_KEY_NAME')
    draft = validate(editor, ai_dirty=True)
    saved = draft.data['llm']
    assert saved['schema_version'] == 1 and saved['remote_approval']
    assert saved['active_profile'] == 'legacy'
    assert selected_settings(saved)['allow_remote'] is True
    assert config.get('llm.enabled') is False


def test_optional_search_age_roundtrip_and_clear_per_stable_identity(editor):
    from cifereca.identities.models import IdentityPreferences
    config, values = editor
    values["identities"][0]["search_target_age"] = "0"
    values["identities"].append(dict(id="bob", label="Bob", directory="bob",
        adept_profile="", languages="en", prefer_vo=False, search_target_age="12"))
    draft = validate(editor)
    config.data = draft.data
    config.save()
    reopened = Config(config.path)
    def age(owner):
        return IdentityPreferences.from_value(reopened.identity(owner)["preferences"]).search_target_age
    assert (age("alice"), age("bob")) == (0, 12)
    values["identities"][0]["search_target_age"] = ""
    values["identities"][1].pop("search_target_age")
    draft = validate((reopened, values), current_dirs={"alice": "alice", "bob": "bob"})
    reopened.data = draft.data
    reopened.save()
    reopened = Config(config.path)
    assert (age("alice"), age("bob")) == (None, 12)
    values["identities"][0]["search_target_age"] = "18"
    with pytest.raises(SettingsValidationError, match="Âge cible"):
        validate((reopened, values), current_dirs={"alice": "alice", "bob": "bob"})
    assert age("bob") == 12
