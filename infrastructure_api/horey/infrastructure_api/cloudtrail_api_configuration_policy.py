"""
CloudtrailAPI config.

"""

from horey.configuration_policy.configuration_policy import ConfigurationPolicy


class CloudtrailAPIConfigurationPolicy(ConfigurationPolicy):
    """
    Main class. No settings: CloudtrailAPI reads the account and region of its EnvironmentAPI.

    """
