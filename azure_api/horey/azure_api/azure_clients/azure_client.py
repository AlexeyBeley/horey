"""
Azure clients' common class.

"""

from azure.identity import ClientSecretCredential
from horey.azure_api.base_entities.azure_account import AzureAccount


class AzureClient:
    """
    Main class.
    """
    CLIENT_CLASS = None

    def __init__(self):
        self._client = None

    @property
    def client(self):
        """
        Session towards Azure API endpoint.
        :return:
        """
        if self._client is None:
            self.connect()
        return self._client

    @client.setter
    def client(self, _):
        """
        Can not be set.
        :param _:
        :return:
        """
        raise ValueError("Can not explicitly set client")

    def connect(self):
        """
        Initiate the session.

        :return:
        """
        account = AzureAccount.get_azure_account()
        for connection_step in account.connection_steps:
            credential = self.get_credential(connection_step)
            # pylint: disable= not-callable
            self._client = self.CLIENT_CLASS(
                credential, connection_step.subscription_id
            )

    @staticmethod
    def get_credential(connection_step=None):
        """
        Service principal credential of a connection step. Default: the current account's last step,
        the one the clients end up connected with.

        :param connection_step:
        :return:
        """

        if connection_step is None:
            connection_step = AzureClient.get_connection_step()
        return ClientSecretCredential(
            tenant_id=connection_step.tenant_id,
            client_id=connection_step.client_id,
            client_secret=connection_step.secret,
        )

    @staticmethod
    def get_connection_step():
        """
        The current account's last connection step.

        :return:
        """

        account = AzureAccount.get_azure_account()
        if account is None or not account.connection_steps:
            raise RuntimeError("Azure account is not set or has no connection steps")
        return account.connection_steps[-1]
