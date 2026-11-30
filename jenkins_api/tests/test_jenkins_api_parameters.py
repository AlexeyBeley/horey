"""
Testing JenkinsAPI job and build parameters parsing. Offline: the Jenkins server is mocked.

"""

from unittest.mock import MagicMock

import pytest

from horey.jenkins_api.jenkins_api import JenkinsAPI
from horey.jenkins_api.jenkins_api_configuration_policy import JenkinsAPIConfigurationPolicy

# pylint: disable= missing-function-docstring

JOB_INFO = {
    "property": [
        {"_class": "jenkins.model.BuildDiscarderProperty"},
        {"_class": "hudson.model.ParametersDefinitionProperty", "parameterDefinitions": [
            {"_class": "hudson.model.StringParameterDefinition", "name": "BRANCH", "type": "StringParameterDefinition",
             "description": "Branch to build",
             "defaultParameterValue": {"_class": "hudson.model.StringParameterValue", "value": "main"}},
            {"_class": "hudson.model.ChoiceParameterDefinition", "name": "ENV", "type": "ChoiceParameterDefinition",
             "description": "", "choices": ["dev-horey", "prod-horey"],
             "defaultParameterValue": {"_class": "hudson.model.StringParameterValue", "value": "dev-horey"}},
            {"_class": "hudson.model.PasswordParameterDefinition", "name": "TOKEN",
             "type": "PasswordParameterDefinition",
             "defaultParameterValue": {"_class": "hudson.model.PasswordParameterValue", "value": "token-horey"}},
        ]},
    ],
    "actions": [
        {"_class": "hudson.model.ParametersDefinitionProperty", "parameterDefinitions": [
            {"name": "BRANCH", "type": "StringParameterDefinition"},
            {"name": "DRY_RUN", "type": "BooleanParameterDefinition",
             "defaultParameterValue": {"_class": "hudson.model.BooleanParameterValue", "value": False}}]},
        {}, None,
    ],
}


@pytest.fixture(name="jenkins_api")
def fixture_jenkins_api() -> JenkinsAPI:
    api = JenkinsAPI(JenkinsAPIConfigurationPolicy())
    api._server = MagicMock()  # pylint: disable= protected-access
    return api


@pytest.mark.unit
def test_parse_job_parameter_definitions() -> None:
    assert JenkinsAPI.parse_job_parameter_definitions(JOB_INFO) == [
        {"name": "BRANCH", "type": "StringParameterDefinition", "default": "main", "description": "Branch to build",
         "choices": None},
        {"name": "ENV", "type": "ChoiceParameterDefinition", "default": "dev-horey", "description": None,
         "choices": ["dev-horey", "prod-horey"]},
        {"name": "TOKEN", "type": "PasswordParameterDefinition", "default": None, "description": None,
         "choices": None},
        {"name": "DRY_RUN", "type": "BooleanParameterDefinition", "default": False, "description": None,
         "choices": None},
    ]
    assert not JenkinsAPI.parse_job_parameter_definitions({"property": [], "actions": []})
    assert not JenkinsAPI.parse_job_parameter_definitions({})


@pytest.mark.unit
def test_get_job_parameters(jenkins_api: JenkinsAPI) -> None:
    jenkins_api.server.get_job_info.return_value = JOB_INFO
    assert [parameter["name"] for parameter in jenkins_api.get_job_parameters("folder-horey/job-horey")] == [
        "BRANCH", "ENV", "TOKEN", "DRY_RUN"]
    jenkins_api.server.get_job_info.assert_called_once_with("folder-horey/job-horey")


@pytest.mark.unit
def test_get_build_parameters(jenkins_api: JenkinsAPI) -> None:
    jenkins_api.server.get_build_info.return_value = {"actions": [
        {"_class": "hudson.model.CauseAction", "causes": []},
        {},
        {"_class": "hudson.model.ParametersAction", "parameters": [
            {"_class": "hudson.model.StringParameterValue", "name": "BRANCH", "value": "branch-horey"},
            {"_class": "hudson.model.PasswordParameterValue", "name": "TOKEN", "value": "token-horey"},
            {"_class": "hudson.model.BooleanParameterValue", "name": "DRY_RUN", "value": True}]}]}
    assert jenkins_api.get_build_parameters("job-horey", 7) == {"BRANCH": "branch-horey", "TOKEN": None,
                                                                "DRY_RUN": True}
    jenkins_api.server.get_build_info.assert_called_once_with("job-horey", 7)
