from ok.util.GlobalConfig import CREATE_DESKTOP_SHORTCUT, CREATE_START_MENU_SHORTCUT, create_basic_options

from cloud.launcher import WindowChoiceApp
from src.config import config


def main(*, debug=False, cloud_profile=None):
    import pyappify

    launch_config = config.copy()
    launch_config["onetime_tasks"] = [
        ["cloud.window_route", name] if name == "RunRouteTask" else [module, name]
        for module, name in config["onetime_tasks"]
    ]
    if cloud_profile is not None:
        launch_config["config_folder"] = "configs/cloud"
    if debug:
        launch_config['debug'] = True

    if pyappify.pyappify_version:
        WindowChoiceApp(launch_config, cloud_profile=cloud_profile).start()
        return

    shortcut_defaults = {CREATE_DESKTOP_SHORTCUT: False, CREATE_START_MENU_SHORTCUT: False}
    basic_options = create_basic_options(enable_blur=callable(launch_config.get('blur_area')))
    basic_options.default_config.update(shortcut_defaults)
    launch_config['global_configs'] = [*launch_config.get('global_configs', ()), basic_options]
    launch_config.setdefault('check_updates_on_startup', False)

    app = WindowChoiceApp(launch_config, cloud_profile=cloud_profile)
    # ok-script 3.0.13 rewrites shortcut defaults during Basic Options registration.
    basic_options.default_config.update(shortcut_defaults)
    app.start()


if __name__ == '__main__':
    main()
