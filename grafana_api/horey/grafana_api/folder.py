"""
Grafana Folder class
"""
from typing import Any

from horey.grafana_api.grafana_object import GrafanaObject


class Folder(GrafanaObject):
    """
    Main class

    """

    API_VERSION = "folder.grafana.app/v1"
    KIND = "Folder"
    PARENT_ANNOTATION_KEY = "grafana.app/folder"

    def __init__(self, dict_src):
        super().__init__()
        self.kind = None
        self.api_version = None
        self.metadata = None
        self.spec = None
        self.status = None

        options = {
            "apiVersion": self.init_default,
            "kind": self.init_default,
            "metadata": self.init_default,
            "spec": self.init_default,
            "status": self.init_default
        }
        self.init_values(dict_src, options)

    @classmethod
    def new(cls, title: str, uid: str, parent_uid: str | None = None, description: str | None = None) -> "Folder":
        """
        New folder object, not yet created on the server.

        :param title:
        :param uid: metadata.name
        :param parent_uid: None - top level folder.
        :param description:
        :return:
        """

        metadata: dict[str, Any] = {"name": uid}
        if parent_uid:
            metadata["annotations"] = {cls.PARENT_ANNOTATION_KEY: parent_uid}
        spec = {"title": title}
        if description:
            spec["description"] = description
        return cls({"apiVersion": cls.API_VERSION, "kind": cls.KIND, "metadata": metadata, "spec": spec})

    @property
    def title(self) -> str | None:
        """
        spec.title

        :return:
        """

        return (self.spec or {}).get("title")

    @property
    def parent_uid(self) -> str | None:
        """
        Parent folder uid from the grafana.app/folder annotation. None - top level folder.

        :return:
        """

        return ((self.metadata or {}).get("annotations") or {}).get(self.PARENT_ANNOTATION_KEY) or None

    def generate_create_request(self) -> dict[str, Any]:
        """
        Generates folder create request.

        :return:
        """

        metadata: dict[str, Any] = {"name": (self.metadata or {})["name"]}
        if self.parent_uid:
            metadata["annotations"] = {self.PARENT_ANNOTATION_KEY: self.parent_uid}
        spec = {"title": self.title}
        if (self.spec or {}).get("description"):
            spec["description"] = (self.spec or {})["description"]
        return {"apiVersion": self.API_VERSION, "kind": self.KIND, "metadata": metadata, "spec": spec}
