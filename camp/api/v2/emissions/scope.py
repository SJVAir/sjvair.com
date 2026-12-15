from camp.apps.emissions import stats

# The explorer pages default to PM2.5; API callers who send no `pollutant` keep getting NOx.
API_DEFAULT_CRITERIA = 'nox'


def resolve_scope(params):
    """stats.resolve_scope with the API's own criteria default."""
    if params.get('toxics') != '1' and not params.get('pollutant'):
        params = {key: params[key] for key in params}
        params['pollutant'] = API_DEFAULT_CRITERIA
    return stats.resolve_scope(params)
