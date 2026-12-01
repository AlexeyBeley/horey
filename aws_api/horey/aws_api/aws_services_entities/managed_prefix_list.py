"""
AWS EC2 managed prefix list representation.
"""

from horey.aws_api.aws_services_entities.aws_object import AwsObject


class ManagedPrefixList(AwsObject):
    """
    Managed prefix list: a named, versioned set of CIDRs referenced by security group rules and route tables.
    """

    AWS_OWNER_ID = "AWS"

    def __init__(self, dict_src, from_cache=False):
        super().__init__(dict_src)
        self.instances = []
        self.entries = []
        self.associations = []
        self.max_entries = None
        self.address_family = None
        self.version = None
        self.state = None
        self.owner_id = None
        self._region = None

        if from_cache:
            self._init_object_from_cache(dict_src)
            return

        self.update_from_raw_create(dict_src)

    def _init_object_from_cache(self, dict_src):
        """
        Init from cache

        :param dict_src:
        :return:
        """

        options = {}
        self._init_from_cache(dict_src, options)

    def add_entry_from_raw_response(self, raw_value):
        """
        Add entry from raw server response.

        @param raw_value:
        @return:
        """

        entry = self.Entry(raw_value)
        self.entries.append(entry)

    def add_association_from_raw_response(self, raw_value):
        """
        Add association from raw server response.

        @param raw_value:
        @return:
        """

        entry = self.Association(raw_value)
        self.associations.append(entry)

    @property
    def aws_managed(self):
        """
        AWS-managed prefix lists (e.g. com.amazonaws.<region>.s3) can not be modified or deleted.

        :return:
        """

        return self.owner_id == self.AWS_OWNER_ID

    def get_status(self):
        """
        State: create-in-progress, create-complete, modify-complete, delete-complete, ...-failed, etc.

        :return:
        """

        if self.state is None:
            raise self.UndefinedStatusError(f"Prefix list {self.id} state is not set")
        return self.state

    def get_entries_modify_request(self, managed_prefix_list, declarative):
        """
        Generate modifying request.

        @param managed_prefix_list:
        @param declarative: Remove undesired entries.
        @return:
        """

        if not declarative:
            return self.get_entries_add_request(managed_prefix_list)

        return self.get_entries_add_remove_request(managed_prefix_list)

    def get_entries_add_request(self, dst_managed_prefix_list):
        """
        Only add entries - do not remove.

        @param dst_managed_prefix_list:
        @return:
        """

        request_entries = []
        self_cidr_descriptions = {
            entry.cidr: entry.description for entry in self.entries
        }
        for dst_managed_prefix_list_entry in dst_managed_prefix_list.entries:
            if (
                    dst_managed_prefix_list_entry.cidr not in self_cidr_descriptions
                    or dst_managed_prefix_list_entry.description
                    != self_cidr_descriptions[dst_managed_prefix_list_entry.cidr]
            ):
                request_entries.append(dst_managed_prefix_list_entry.generate_entry_request())

        if len(request_entries) == 0:
            return None

        request = {
            "CurrentVersion": self.version,
            "PrefixListId": self.id,
            "AddEntries": request_entries,
        }
        return request

    def get_entries_add_remove_request(self, desired_prefix_list):
        """
        Get declarative modifying request: the entries become exactly the desired ones.
        A CIDR with a changed description is re-added (AWS updates the description), CIDRs missing in the
        desired list are removed.

        @param desired_prefix_list:
        @return: None if no change needed.
        """

        self_cidr_descriptions = {entry.cidr: entry.description for entry in self.entries}
        desired_cidrs = {entry.cidr for entry in desired_prefix_list.entries}

        request_entries_add = [entry.generate_entry_request() for entry in desired_prefix_list.entries
                               if entry.cidr not in self_cidr_descriptions
                               or entry.description != self_cidr_descriptions[entry.cidr]]
        request_entries_remove = [{"Cidr": entry.cidr} for entry in self.entries if entry.cidr not in desired_cidrs]

        if not request_entries_add and not request_entries_remove:
            return None

        request = {
            "CurrentVersion": self.version,
            "PrefixListId": self.id,
        }
        if request_entries_add:
            request["AddEntries"] = request_entries_add
        if request_entries_remove:
            request["RemoveEntries"] = request_entries_remove
        return request

    def generate_create_request(self):
        """
        Generate creation request

        @return:
        """

        request = {
            "PrefixListName": self.name,
            "MaxEntries": self.max_entries,
            "AddressFamily": self.address_family,
            "Entries": [entry.generate_entry_request() for entry in self.entries],
        }
        if self.tags:
            request["TagSpecifications"] = [{"ResourceType": "prefix-list", "Tags": self.tags}]

        return request

    def generate_resize_request(self, max_entries):
        """
        Change MaxEntries. AWS refuses changing the entries in the same request.

        @param max_entries:
        @return:
        """

        return {"PrefixListId": self.id, "CurrentVersion": self.version, "MaxEntries": max_entries}

    def generate_dispose_request(self):
        """
        delete_managed_prefix_list request.

        @return:
        """

        return {"PrefixListId": self.id}

    def update_from_raw_create(self, dict_src):
        """
        Update self information from raw server reply.

        @param dict_src:
        @return:
        """

        init_options = {
            "PrefixListId": lambda x, y: self.init_default_attr(
                x, y, formatted_name="id"
            ),
            "AddressFamily": self.init_default_attr,
            "State": self.init_default_attr,
            "PrefixListArn": lambda x, y: self.init_default_attr(
                x, y, formatted_name="arn"
            ),
            "PrefixListName": lambda x, y: self.init_default_attr(
                x, y, formatted_name="name"
            ),
            "MaxEntries": self.init_default_attr,
            "Version": self.init_default_attr,
            "Tags": self.init_default_attr,
            "OwnerId": self.init_default_attr,
            "StateMessage": self.init_default_attr,
            "IpamPrefixListResolverTargetId": self.init_default_attr,
            "IpamPrefixListResolverSyncEnabled": self.init_default_attr,
        }

        self.init_attrs(dict_src, init_options)

    class Entry(AwsObject):
        """
        Entry representation

        """

        def __init__(self, dict_src, from_cache=False):
            super().__init__(dict_src)
            self.instances = []
            self.cidr = None
            self.description = None

            if from_cache:
                self._init_object_from_cache(dict_src)
                return

            init_options = {
                "Cidr": self.init_default_attr,
                "Description": self.init_default_attr,
            }

            self.init_attrs(dict_src, init_options)

        def generate_entry_request(self):
            """
            Entry in create/modify requests. Description is optional.

            :return:
            """

            request = {"Cidr": self.cidr}
            if self.description is not None:
                request["Description"] = self.description
            return request

        def _init_object_from_cache(self, dict_src):
            """
            Init from cache
            :param dict_src:
            :return:
            """
            options = {}
            self._init_from_cache(dict_src, options)

    class Association(AwsObject):
        """
        Association representation class

        """

        def __init__(self, dict_src, from_cache=False):
            super().__init__(dict_src)
            self.instances = []

            if from_cache:
                self._init_object_from_cache(dict_src)
                return

            init_options = {
                "ResourceId": self.init_default_attr,
                "ResourceOwner": self.init_default_attr,
            }

            self.init_attrs(dict_src, init_options)

        def _init_object_from_cache(self, dict_src):
            """
            Init from cache

            :param dict_src:
            :return:
            """

            options = {}
            self._init_from_cache(dict_src, options)
